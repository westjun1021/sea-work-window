from datetime import timedelta

import pytest
from conftest import HOUR, KEY, NOW
from fastapi.testclient import TestClient

from seawindow.collect import run_all
from seawindow.config import Settings
from seawindow.web.app import create_app


@pytest.fixture
def web(engine, settings) -> TestClient:
    return TestClient(create_app(engine, settings, clock=lambda: NOW))


@pytest.fixture
def filled(engine, client, settings, web) -> TestClient:
    run_all(engine, client, settings, NOW)
    return web


def test_처음_켰을_때도_모든_화면이_열린다(web):
    assert "예보를 아직 받지 못했어요" in web.get("/").text
    assert "채점할 자료를 모으는 중이에요" in web.get("/score").text
    assert "처음 수집하는 중이에요" in web.get("/status").text
    assert web.get("/limits").status_code == 200


def test_날씨가_좋으면_지금_작업할_수_있다고_한다(filled):
    page = filled.get("/").text
    assert "지금 작업할 수 있어요" in page
    assert "72시간" not in page


def test_바람이_세면_이유와_다음_시간을_알려_준다(engine, client, weather, settings, web):
    calm_from = NOW.replace(minute=0) + HOUR * 14  # 내일 09시
    weather.wind = lambda model, t: 20.0 if t < calm_from else 5.0
    run_all(engine, client, settings, NOW)
    page = web.get("/").text
    assert "내일 09시부터 작업할 수 있어요" in page
    assert "바람 예보 5개가 모두 기준을 넘어요(최대 20m/s, 기준 15m/s)" in page


def test_낮에만_보기(filled):
    page = filled.get("/?day=true").text
    assert "내일 07시부터 작업할 수 있어요" in page
    assert "해가 져서" in page


def test_주소의_값이_틀려도_첫_화면을_보여_준다(filled):
    assert filled.get("/?spot=없는곳&work=없는작업").status_code == 200


def test_API와_화면이_같은_판정을_한다(filled):
    plan = filled.get("/api/plan?spot=gamcheon&work=cargo").json()
    assert plan["spot"]["name"] == "감천항"
    assert plan["work"]["limits"] == {"wind": 14, "gust": 16, "wave": 3}
    assert plan["windows"][0]["hours"] == 72
    assert {h["state"] for h in plan["hours"]} == {"ok"}


def test_기준을_만들고_고치고_지운다(filled):
    made = filled.post("/api/works", json={"name": " 용접 보수 ", "wind": 4, "day_only": True})
    assert made.status_code == 201
    work_id = made.json()["id"]
    assert "용접 보수" in filled.get("/limits").text
    assert "3일 안에는 작업할 수 있는 시간이 없어요" in filled.get(f"/?work={work_id}").text

    assert filled.put(f"/api/works/{work_id}", json={"name": "용접 보수", "wind": 8}).status_code == 204
    assert "지금 작업할 수 있어요" in filled.get(f"/?work={work_id}").text
    assert filled.delete(f"/api/works/{work_id}").status_code == 204
    assert "용접 보수" not in filled.get("/limits").text


@pytest.mark.parametrize(
    "body",
    [
        {"name": "기준 없음"},
        {"name": "", "wind": 5},
        {"name": "가" * 21, "wind": 5},
        {"name": "음수", "wind": -1},
        {"name": "너무 큼", "wave": 99},
    ],
)
def test_잘못된_기준은_받지_않는다(web, body):
    assert web.post("/api/works", json=body).status_code == 422


def test_기본_기준은_고치거나_지울_수_없다(web):
    assert web.put("/api/works/barge", json={"name": "바꿈", "wind": 30}).status_code == 404
    assert web.delete("/api/works/barge").status_code == 404


def test_이름에_넣은_태그는_글자로만_보인다(web):
    web.post("/api/works", json={"name": "<b>x</b>", "wind": 5})
    page = web.get("/limits").text
    assert "<b>x</b>" not in page
    assert "&lt;b&gt;x&lt;/b&gt;" in page


def test_알림을_켜고_끈다(filled):
    assert filled.put("/api/watch", json={"spot": "gamcheon", "work": "cargo", "on": True}).status_code == 204
    assert 'aria-checked="true" id="watch"' in filled.get("/?spot=gamcheon&work=cargo").text
    filled.put("/api/watch", json={"spot": "gamcheon", "work": "cargo", "on": False})
    assert 'aria-checked="false" id="watch"' in filled.get("/?spot=gamcheon&work=cargo").text
    assert filled.put("/api/watch", json={"spot": "없음", "work": "cargo", "on": True}).status_code == 404


def test_공개_서버에서는_바꿀_수_없다(engine, tmp_path):
    web = TestClient(create_app(engine, Settings("", tmp_path, read_only=True), clock=lambda: NOW))
    for method, path, body in [
        ("POST", "/api/works", {"name": "x", "wind": 5}),
        ("PUT", "/api/works/my-1", {"name": "x", "wind": 5}),
        ("DELETE", "/api/works/my-1", None),
        ("PUT", "/api/watch", {"spot": "bukhang", "work": "cargo", "on": True}),
        ("PUT", "/api/key", {"key": KEY}),
    ]:
        assert web.request(method, path, json=body).status_code == 403, path
    # 누를 수 없는 것은 보여 주지도 않는다
    assert "기준 추가" not in web.get("/").text
    assert "바뀌면 알림" not in web.get("/").text
    assert "<form" not in web.get("/limits").text + web.get("/status").text
    assert "알림 받기" not in web.get("/status").text


def test_공개_서버의_화면은_스스로_서버를_깨우지_않는다(engine, tmp_path, web):
    """열어 둔 탭이 알림을 물으면 무료 서버가 잠들지 못한다."""
    public = TestClient(create_app(engine, Settings("", tmp_path, read_only=True), clock=lambda: NOW))
    assert "data-read-only" in public.get("/").text
    assert "data-read-only" not in web.get("/").text


def test_검색_로봇에는_첫_화면만_연다(web):
    assert web.get("/robots.txt").text.splitlines() == ["User-agent: *", "Allow: /$", "Disallow: /"]


def test_다른_주소로_속여_들어오면_막는다(web):
    assert web.get("/", headers={"host": "evil.example"}).status_code == 400


def test_수집이_끊기면_건강_검사가_503이_된다(engine, client, settings, filled):
    assert filled.get("/healthz").status_code == 200
    later = TestClient(create_app(engine, settings, clock=lambda: NOW + timedelta(hours=4)))
    response = later.get("/healthz")
    assert response.status_code == 503
    assert "바람 예보" in response.json()["down"]
    assert later.get("/livez").status_code == 200  # 서버 자체는 살아 있다


def test_모니터링_숫자(filled):
    filled.get("/")
    body = filled.get("/metrics").text
    assert 'seawindow_source_up{source="wind_forecast"} 1.0' in body
    assert 'seawindow_http_requests_total{path="/",status="200"} 1.0' in body


def test_성적표_화면(engine, client, weather, settings, web):
    top = NOW.replace(minute=0)
    weather.actual_knots = lambda t: 20 if (top - t) / HOUR % 24 == 5 else 6  # 하루에 한 시간씩 6일
    weather.lead = lambda model, lead, t: 9.0 if model == "jma_msm" else 3.0
    run_all(engine, client, settings, NOW)
    page = web.get("/score").text
    assert "7m/s\u00a0이상 분 6시간을 모두 놓쳤어요" in page
    assert "가장 센 바람은 10.3m/s였어요" in page
    scores = {s["name"]: s for s in web.get("/api/score").json()["scores"]}
    assert scores["일본 JMA"]["caught"] == 6
    assert scores["하나라도 넘으면 멈춤"]["caught"] == 6
    assert scores["늘 가능하다고 답하기"]["accuracy"] > 0.95


def test_사흘_전_예보가_없는_기관은_빼고_채점한다(engine, client, weather, settings, web):
    weather.lead = lambda model, lead, t: None if (model, lead) == ("jma_msm", 3) else 5.0
    run_all(engine, client, settings, NOW)
    assert "일본 JMA는 사흘 전 예보가 없어서 빠졌어요" in web.get("/score?lead=3").text
    assert "빠졌어요" not in web.get("/score?lead=1").text
    assert web.get("/api/score?lead=3").json()["scores"][0]["hours"] > 24 * 4


def test_돌풍이_평균풍속보다_작게_오면_평균풍속으로_본다(engine, client, weather, settings, web):
    weather.wind = lambda model, t: 12.0 if model == "gfs_seamless" else 5.0
    weather.gust = lambda model, t: 3.0 if model == "gfs_seamless" else 8.0
    run_all(engine, client, settings, NOW)
    [gust] = web.get("/api/plan?work=crane-setup").json()["factors"]
    assert {m["name"]: m["values"][0] for m in gust["models"]}["미국 NCEP"] == 12.0


def test_보안_머리글(web):
    headers = web.get("/").headers
    assert "default-src 'self'" in headers["content-security-policy"]
    assert headers["x-content-type-options"] == "nosniff"
