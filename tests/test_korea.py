"""인증키로 받는 자료: 기상청 단기예보와 가덕도 조위관측소."""

import logging
import time
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from conftest import HOUR, KEY, NOW
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from seawindow import worker as worker_module
from seawindow.catalog import AIRPORT, GADEOK, KMA, SPOTS
from seawindow.collect import KOREA, LEAD, SEA, WIND, run_all, sources
from seawindow.config import KEY_NAME, KST, clean_key, save_key
from seawindow.db import fetch_log, forecast_run, forecast_value, lead_forecast, observation
from seawindow.sources import kma, tide
from seawindow.sources.http import SourceError
from seawindow.web.app import create_app
from seawindow.worker import Worker

ENCODED = "abcDEF0123456789%2B%2FabcDEF0123456789%2B%2FabcDEF0123456789%3D%3D"


def korean(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 12, day, hour, minute, tzinfo=KST)


# --- 인증키 ---


@pytest.mark.parametrize("pasted", [KEY, ENCODED, f"  {KEY}\n", KEY[:20] + "\n" + KEY[20:]])
def test_어떤_모양으로_붙여_넣어도_같은_키가_된다(pasted):
    assert clean_key(pasted) == KEY


@pytest.mark.parametrize("pasted", ["", "짧음", "https://www.data.go.kr/", "a" * 300, "abc def; rm -rf / " * 3])
def test_인증키가_아닌_것은_받지_않는다(pasted):
    assert clean_key(pasted) is None


def test_인증키만_바꾸고_나머지_설정은_그대로_둔다(tmp_path):
    path = tmp_path / ".env"
    path.write_text(f"# 메모\nDB_PASSWORD=hello\n{KEY_NAME}=old\n", encoding="utf-8")
    save_key(path, KEY)
    assert path.read_text(encoding="utf-8") == f"# 메모\nDB_PASSWORD=hello\n{KEY_NAME}={KEY}\n"
    assert [f.name for f in tmp_path.iterdir()] == [".env"]


def test_화면에서_넣으면_바로_쓰이고_다시_보여_주지_않는다(engine, settings):
    called = []
    web = TestClient(create_app(engine, settings, clock=lambda: NOW, on_new_key=lambda: called.append(1)))
    assert sources(settings)[-1] == LEAD
    assert "일반 인증키" in web.get("/status").text
    response = web.put("/api/key", json={"key": ENCODED})
    assert (response.status_code, response.text, called) == (204, "", [1])
    assert sources(settings)[-2:] == [KOREA, SEA]
    page = web.get("/status").text
    assert "인증키가 들어 있어요" in page and "기상청 예보" in page
    assert KEY not in page and ENCODED not in page


def test_틀린_모양이면_저장하지_않는다(engine, settings):
    web = TestClient(create_app(engine, settings, clock=lambda: NOW))
    response = web.put("/api/key", json={"key": "https://www.data.go.kr"})
    assert response.status_code == 422
    assert "인증키 모양이 아니에요" in response.json()["detail"]
    assert not settings.env_file.exists()


def test_공개_서버에서는_인증키를_넣을_수_없다(engine, settings):
    from dataclasses import replace

    web = TestClient(create_app(engine, replace(settings, read_only=True), clock=lambda: NOW))
    assert web.put("/api/key", json={"key": KEY}).status_code == 403
    assert "key-form" not in web.get("/status").text


def test_키가_틀리면_이유를_알려_주고_키는_남기지_않는다(engine, client, weather, with_key, caplog):
    weather.accepted_key = "다른 키"
    with caplog.at_level(logging.DEBUG):
        results = {r.source: r for r in run_all(engine, client, with_key, NOW)}
    assert results[WIND].ok
    for source in (KOREA, SEA):
        assert results[source].message == "인증키가 등록되지 않았거나 활용신청이 아직 승인되지 않음"
    with engine.connect() as conn:
        messages = " ".join(conn.execute(select(fetch_log.c.message)).scalars())
    assert KEY not in messages + caplog.text and KEY[:20] not in messages + caplog.text


@pytest.mark.parametrize(("status", "expected"), [(401, "승인"), (403, "승인"), (429, "횟수"), (500, "500")])
def test_상태_코드로_거절해도_알아듣는다(client, weather, status, expected):
    weather.broken["apis"] = status
    with pytest.raises(SourceError, match=expected):
        tide.fetch_day(client, KEY, GADEOK, NOW.date())


# --- 기상청 단기예보 ---


@pytest.mark.parametrize(
    ("place", "grid"),
    [((37.5665, 126.9780), (60, 127)), ((35.1796, 129.0756), (98, 76)), ((33.4996, 126.5312), (53, 38))],
)
def test_격자_번호(place, grid):
    """서울, 부산, 제주는 기상청이 공개한 격자표와 맞는지 확인했다."""
    assert kma.to_grid(*place) == grid


@pytest.mark.parametrize(
    ("now", "issued"),
    [
        (korean(23, 0, 5), korean(22, 23)),
        (korean(23, 2, 11), korean(22, 23)),
        (korean(23, 2, 12), korean(23, 2)),
        (korean(23, 16, 59), korean(23, 14)),
        (korean(23, 23, 59), korean(23, 23)),
    ],
)
def test_가장_최근_발표_시각(now, issued):
    assert kma.last_issue(now) == issued


def test_발표가_늦으면_앞의_발표를_쓴다(client, weather):
    assert kma.fetch_issue(client, KEY, (98, 74), NOW).issued_at == korean(22, 17)
    weather.korea_ready = False
    assert kma.fetch_issue(client, KEY, (98, 74), NOW).issued_at == korean(22, 14)


def test_육지의_파고_0과_빈_값은_없는_것으로_본다(client, weather):
    weather.korea = lambda name, t: 0 if name == "WAV" else (None if t.hour == 0 else 7.5)
    points = kma.fetch_issue(client, KEY, (98, 74), NOW).points
    assert {p.wave for p in points} == {None}
    assert {p.wind for p in points} == {7.5}
    assert all(p.valid_at.hour != 0 for p in points)


def test_여러_쪽에_나뉜_예보를_모두_받는다(client, weather, monkeypatch):
    monkeypatch.setattr(kma, "PAGE_SIZE", 50)
    points = kma.fetch_issue(client, KEY, (98, 74), NOW).points
    assert len(points) == 76
    assert len(weather.calls) == 5  # 76시간 x 3가지 = 228줄


def test_기상청_예보가_시간표에_함께_나온다(engine, client, weather, with_key):
    weather.korea = lambda name, t: {"WSD": 20.0, "WAV": 0.5}[name]
    run_all(engine, client, with_key, NOW)
    web = TestClient(create_app(engine, with_key, clock=lambda: NOW))
    wind, wave = web.get("/api/plan").json()["factors"]
    assert wind["models"][0]["name"] == wave["models"][0]["name"] == "한국 기상청"
    assert "바람 예보 6개 중 1개가 기준을 넘어요" in web.get("/").text  # 다섯은 5m/s, 기상청만 20m/s


def test_앞바다마다_기상청_예보를_저장한다(engine, client, with_key):
    run_all(engine, client, with_key, NOW)
    with engine.connect() as conn:
        kinds = conn.execute(select(forecast_run.c.spot, forecast_run.c.kind).where(forecast_run.c.model == KMA)).all()
        hours = conn.execute(
            select(func.count()).select_from(forecast_value.join(forecast_run)).where(forecast_run.c.model == KMA)
        ).scalar()
    assert set(kinds) == {(s.id, kind) for s in SPOTS for kind in ("wind", "wave")}
    assert hours == 76 * 8


def test_며칠_전_예보는_나중_발표로_바꾸되_하루_안쪽은_쓰지_않는다(engine, client, weather, with_key):
    target = korean(24, 12).astimezone(UTC)
    seen = {}
    for hours in range(0, 45, 3):  # 발표할 때마다 예보가 1씩 커진다
        weather.now = NOW + HOUR * hours
        weather.korea = lambda name, t, h=hours: {"WSD": 10.0 + h, "WAV": 0.5}[name]
        run_all(engine, client, with_key, weather.now, only={KOREA})
        with engine.connect() as conn:
            seen[hours] = dict(
                conn.execute(
                    select(lead_forecast.c.lead_day, lead_forecast.c.wind).where(
                        lead_forecast.c.station == AIRPORT.id,
                        lead_forecast.c.model == KMA,
                        lead_forecast.c.valid_at == target,
                    )
                ).all()
            )
    # 22일 17시 발표(0시간째)에서 24일 12시까지는 43시간. 하루 전 자리는 23일 11시 발표까지 바뀌고 멈춘다
    assert seen[0] == {1: 10.0}
    assert seen[18] == {1: 28.0}
    assert seen[42] == {1: 28.0}


# --- 가덕도 조위관측소 ---


def test_정시_앞뒤_10분을_평균한다(client, weather):
    weather.sea = lambda t: {50: 3.0, 0: 6.0, 10: 9.0}.get(t.minute, 100.0)
    found = tide.fetch_day(client, KEY, GADEOK, NOW.astimezone(KST).date())
    by_hour = {o.observed_at.astimezone(KST).hour: o.wind for o in found}
    assert by_hour[0] == 7.5  # 하루의 첫 정시는 앞 10분이 없어 둘만 평균한다
    assert by_hour[9] == 6.0
    assert by_hour[19] == 4.5  # 지금은 19시 7분이라 뒤 10분이 아직 없다. 다음에 받을 때 고쳐진다
    assert max(by_hour) == 19


def test_빈_값이_많으면_그_시각은_버린다(client, weather):
    weather.sea = lambda t: None if t.astimezone(KST).hour == 9 and t.minute in (0, 10) else 6.0
    hours = {o.observed_at.astimezone(KST).hour for o in tide.fetch_day(client, KEY, GADEOK, NOW.date())}
    assert 9 not in hours and {8, 10} <= hours


def test_다른_관측소_값이_오면_저장하지_않는다(client):
    from dataclasses import replace

    with pytest.raises(SourceError, match="부산이 아닌 가덕도"):
        tide.fetch_day(client, KEY, replace(GADEOK, name="부산"), NOW.date())


def test_받다가_끊기면_다음에_이어서_받는다(engine, client, weather, with_key):
    asked = lambda: [r.url.params["reqDate"] for r in weather.calls if "surveyWind" in r.url.path]  # noqa: E731
    weather.sea = lambda t: 6.0 if t < korean(20, 0) else (_ for _ in ()).throw(httpx.ConnectError("끊김"))
    [result] = run_all(engine, client, with_key, NOW, only={SEA})
    assert not result.ok
    weather.sea, weather.calls = lambda t: 6.0, []
    [result] = run_all(engine, client, with_key, NOW, only={SEA})
    assert result.ok
    assert asked() == ["20261219", "20261220", "20261221", "20261222"]
    with engine.connect() as conn:
        first = conn.execute(select(func.min(observation.c.observed_at)).where(observation.c.station == GADEOK.id))
        assert first.scalar() == korean(17, 0)


def test_바다_관측이_모이면_성적표가_가덕도로_열린다(engine, client, weather, with_key):
    weather.sea = lambda t: 14.0 if t.hour == 3 else 4.0
    run_all(engine, client, with_key, NOW)
    web = TestClient(create_app(engine, with_key, clock=lambda: NOW))
    page = web.get("/score").text
    assert "가덕도 실측" in page and "10m/s\u00a0이상 분" in page and "김해공항</a>" in page
    assert "한국 기상청은 지난 예보를 주지 않아서" in web.get("/score?lead=1").text
    assert web.get("/api/score?station=RKPK").json()["station"]["name"] == "김해공항"


def test_시간표에서_며칠_전_예보까지_믿을_수_있는지_알려_준다(engine, client, weather, with_key):
    web = TestClient(create_app(engine, with_key, clock=lambda: NOW))
    assert "이 규칙은" not in web.get("/").text
    weather.sea = lambda t: 14.0 if t.hour == 3 else 4.0  # 엿새 동안 하루 한 시간씩 10m/s를 넘는다
    weather.lead = lambda model, lead, t: 12.0 if t.hour == 3 and lead < 3 else 5.0
    run_all(engine, client, with_key, NOW)
    page = web.get("/").text
    assert "가덕도에 10m/s\u00a0이상 분 6시간을" in page
    assert "하루 전에 6시간, 이틀 전에 6시간, 사흘 전에 0시간 알아냈어요" in page
    assert "사흘 뒤 칸은 가까워지면 다시 확인하세요" in page


# --- 수집기 ---


@pytest.fixture
def ticking(monkeypatch, engine, with_key):
    """시계를 빨리 돌리는 수집기. 무엇을 받으려 했는지 적는다."""
    asked = []
    answers = {}

    def fake_run_all(engine, client, settings, now, only=None):
        from seawindow.collect import Result

        names = [s for s in sources(settings) if only is None or s in only]
        asked.append(names)
        with engine.begin() as conn:
            for n in names:
                conn.execute(
                    fetch_log.insert().values(source=n, started_at=now, ok=answers.get(n, True), elapsed_ms=1, rows=1)
                )
        return [Result(n, answers.get(n, True), 1, 1) for n in names]

    monkeypatch.setattr(worker_module, "run_all", fake_run_all)
    monkeypatch.setattr(worker_module, "CHECK_EVERY", 0.01)
    made = Worker(engine, with_key)
    yield made, asked, answers
    made.stop()
    made.join(2)


def wait_for(condition) -> bool:
    for _ in range(300):
        if condition():
            return True
        time.sleep(0.01)
    return False


def test_실패한_것만_다시_받는다(ticking, monkeypatch):
    made, asked, answers = ticking
    monkeypatch.setattr(worker_module, "RETRY_AFTER", timedelta(milliseconds=50))
    answers[SEA] = False
    made.start()
    assert wait_for(lambda: len(asked) >= 3)
    assert len(asked[0]) == 6
    assert asked[1] == asked[2] == [SEA]
    answers[SEA] = True
    assert wait_for(lambda: asked[-1] == [SEA])
    count = len(asked)
    time.sleep(0.2)
    assert len(asked) <= count + 1  # 나은 뒤에는 다음 차례까지 쉰다


def test_인증키를_넣으면_기다리지_않고_받는다(ticking):
    made, asked, _ = ticking
    made.start()
    assert wait_for(lambda: len(asked) == 1)
    time.sleep(0.05)
    assert len(asked) == 1
    made.hurry()
    assert wait_for(lambda: len(asked) == 2)


def test_다시_켰을_때_아직_못_받은_자료가_있으면_바로_받는다(engine, client, settings, weather):
    now = datetime.now(UTC)
    with engine.begin() as conn:
        for source in sources(settings):
            conn.execute(fetch_log.insert().values(source=source, started_at=now, ok=True, elapsed_ms=1, rows=1))
    assert Worker(engine, settings).first_due() > now + timedelta(minutes=50)
    save_key(settings.env_file, KEY)
    assert Worker(engine, settings).first_due() <= datetime.now(UTC)
