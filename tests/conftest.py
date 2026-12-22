"""시험용 가짜 날씨 서버. 응답 모양은 2026-12-22에 실제 서비스에서 받은 것과 같게 만들었다."""

from __future__ import annotations

import os
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from sqlalchemy import text

from seawindow import db
from seawindow.config import KEY_NAME, KST, Settings, save_key
from seawindow.sources.http import new_client

HOUR = timedelta(hours=1)
NOW = datetime(2026, 12, 22, 10, 7, tzinfo=UTC)  # 한국 시각 19:07
KEY = "abcDEF0123456789+/abcDEF0123456789+/abcDEF0123456789=="  # 시험용으로 지어낸 인증키


# 인증키가 틀렸을 때 공공데이터포털이 주는 답. JSON을 달라고 해도 XML로 온다
REFUSED = """<OpenAPI_ServiceResponse><cmmMsgHeader><errMsg>SERVICE ERROR</errMsg>
<returnAuthMsg>SERVICE_KEY_IS_NOT_REGISTERED_ERROR</returnAuthMsg><returnReasonCode>30</returnReasonCode>
</cmmMsgHeader></OpenAPI_ServiceResponse>"""


class FakeWeather:
    """값을 바꿔 가며 상황을 만든다. 값은 (모델, 시각)을 받아 숫자나 None을 돌려주는 함수다."""

    def __init__(self) -> None:
        self.wind: Callable[[str, datetime], float | None] = lambda model, t: 5.0
        self.gust: Callable[[str, datetime], float | None] = lambda model, t: None if "jma" in model else 8.0
        self.wave: Callable[[str, datetime], float | None] = lambda model, t: 0.5
        self.lead: Callable[[str, int, datetime], float | None] = lambda model, lead, t: 5.0
        self.actual_knots: Callable[[datetime], float | None] = lambda t: 10
        self.korea: Callable[[str, datetime], float | None] = lambda name, t: {"WSD": 5.0, "WAV": 0.5}[name]
        self.korea_ready = True  # 가장 최근 발표가 올라왔는지
        self.sea: Callable[[datetime], float | None] = lambda t: 6.0
        self.accepted_key = KEY
        self.now = NOW
        self.broken: dict[str, int | Exception] = {}  # 호스트 앞부분 -> 상태 코드나 예외
        self.wind_unit = "m/s"
        self.calls: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        host = request.url.host
        for prefix, failure in self.broken.items():
            if host.startswith(prefix):
                if isinstance(failure, Exception):
                    raise failure
                return httpx.Response(failure, text="점검 중")
        q = request.url.params
        if host == "api.open-meteo.com":
            return self._blocks(
                q, {"wind_speed_10m": (self.wind, self.wind_unit), "wind_gusts_10m": (self.gust, "m/s")}
            )
        if host == "marine-api.open-meteo.com":
            return self._blocks(q, {"wave_height": (self.wave, "m")})
        if host == "previous-runs-api.open-meteo.com":
            columns = {
                f"wind_speed_10m_previous_day{n}": (lambda m, t, n=n: self.lead(m, n, t), "m/s") for n in (1, 2, 3)
            }
            return self._blocks(q, columns)
        if host == "aviationweather.gov":
            return httpx.Response(200, json=self._metar(int(q["hours"])))
        if host == "mesonet.agron.iastate.edu":
            return httpx.Response(200, text=self._history(q))
        if host == "apis.data.go.kr":
            if q["serviceKey"] != self.accepted_key:
                return httpx.Response(200, text=REFUSED)
            return self._korea(q) if "getVilageFcst" in request.url.path else self._sea(q)
        return httpx.Response(204)

    def _korea(self, q: httpx.QueryParams) -> httpx.Response:
        issued = datetime.strptime(q["base_date"] + q["base_time"], "%Y%m%d%H%M").replace(tzinfo=KST)
        items = []
        if self.korea_ready or issued.astimezone(UTC) < self.now - HOUR * 3:
            for i in range(1, 77):
                t = issued + HOUR * i
                for name in ("TMP", "WSD", "WAV"):
                    value = 12 if name == "TMP" else self.korea(name, t.astimezone(UTC))
                    items.append(
                        {
                            "baseDate": q["base_date"],
                            "baseTime": q["base_time"],
                            "category": name,
                            "fcstDate": f"{t:%Y%m%d}",
                            "fcstTime": f"{t:%H%M}",
                            "fcstValue": str(-999 if value is None else value),
                            "nx": int(q["nx"]),
                            "ny": int(q["ny"]),
                        }
                    )
        if not items:
            return httpx.Response(200, json={"response": {"header": {"resultCode": "03", "resultMsg": "NO_DATA"}}})
        return httpx.Response(200, json={"response": self._sheet(items, q)})

    def _sea(self, q: httpx.QueryParams) -> httpx.Response:
        start = datetime.strptime(q["reqDate"], "%Y%m%d").replace(tzinfo=KST)
        times = [start + timedelta(minutes=int(q["min"]) * i) for i in range(24 * 60 // int(q["min"]))]
        items = []
        for t in times:
            if t <= self.now:
                speed = self.sea(t.astimezone(UTC))
                items.append(
                    {
                        "obsvtrNm": "가덕도",
                        "lat": 35.02417,
                        "lot": 128.81093,
                        "obsrvnDt": f"{t:%Y-%m-%d %H:%M:%S}",
                        "wndrct": 52,
                        "wspd": "-" if speed is None else speed,
                    }
                )
        return httpx.Response(200, json=self._sheet(items, q))

    def _sheet(self, items: list[dict], q: httpx.QueryParams) -> dict:
        page, size = int(q["pageNo"]), int(q["numOfRows"])
        return {
            "header": {"resultCode": "00", "resultMsg": "NORMAL_SERVICE"},
            "body": {
                "items": {"item": items[(page - 1) * size : page * size]},
                "pageNo": page,
                "numOfRows": size,
                "totalCount": len(items),
            },
        }

    def _blocks(self, q: httpx.QueryParams, columns: dict) -> httpx.Response:
        if "start_date" in q:
            first, last = date.fromisoformat(q["start_date"]), date.fromisoformat(q["end_date"])
            days = (last - first).days + 1
        else:
            first, days = self.now.date(), int(q["forecast_days"])
        start = datetime(first.year, first.month, first.day, tzinfo=UTC)
        times = [start + HOUR * i for i in range(days * 24)]
        blocks = []
        for lat, lon in zip(q["latitude"].split(","), q["longitude"].split(","), strict=True):
            hourly: dict = {"time": [f"{t:%Y-%m-%dT%H:%M}" for t in times]}
            units = {"time": "iso8601"}
            for name in q["hourly"].split(","):
                make, unit = columns[name]
                for model in q["models"].split(","):
                    hourly[f"{name}_{model}"] = [make(model, t) for t in times]
                    units[f"{name}_{model}"] = unit
            blocks.append({"latitude": float(lat), "longitude": float(lon), "hourly_units": units, "hourly": hourly})
        return httpx.Response(200, json=blocks[0] if len(blocks) == 1 else blocks)

    def _metar(self, hours: int) -> list[dict]:
        top = self.now.replace(minute=0, second=0, microsecond=0)
        reports = []
        for i in range(hours):
            t = top - HOUR * i
            report = {"icaoId": "RKPK", "obsTime": int(t.timestamp()), "metarType": "METAR", "wdir": 290}
            if self.actual_knots(t) is not None:
                report["wspd"] = self.actual_knots(t)
            reports.append(report)
        return reports

    def _history(self, q: httpx.QueryParams) -> str:
        t = datetime(int(q["year1"]), int(q["month1"]), int(q["day1"]), tzinfo=UTC)
        end = min(datetime(int(q["year2"]), int(q["month2"]), int(q["day2"]), tzinfo=UTC), self.now)
        lines = ["station,valid,sknt,gust"]
        while t < end:
            knots = self.actual_knots(t)
            lines.append(f"RKPK,{t:%Y-%m-%d %H:%M},{'' if knots is None else f'{knots:.2f}'},")
            t += HOUR
        return "\n".join(lines) + "\n"


@pytest.fixture
def weather() -> FakeWeather:
    return FakeWeather()


@pytest.fixture
def client(weather: FakeWeather, monkeypatch) -> httpx.Client:
    monkeypatch.setattr("seawindow.sources.http.time.sleep", lambda seconds: None)
    with new_client(httpx.MockTransport(weather)) as made:
        yield made


@pytest.fixture
def engine(tmp_path: Path):
    """기본은 SQLite. TEST_DATABASE_URL을 주면 같은 시험을 PostgreSQL에서 돌린다."""
    url = os.environ.get("TEST_DATABASE_URL")
    if url:
        clean = db.create_engine(url)
        with clean.begin() as conn:
            names = ", ".join(t.name for t in db.meta.sorted_tables)
            conn.execute(text(f"DROP TABLE IF EXISTS {names} CASCADE"))
        clean.dispose()
    made = db.connect(url or f"sqlite:///{(tmp_path / 'test.db').as_posix()}")
    yield made
    made.dispose()


@pytest.fixture
def settings(tmp_path: Path, monkeypatch) -> Settings:
    monkeypatch.delenv(KEY_NAME, raising=False)
    return Settings(database_url="", data_dir=tmp_path, backfill_days=5, env_file=tmp_path / ".env")


@pytest.fixture
def with_key(settings: Settings) -> Settings:
    """인증키를 넣은 설정."""
    save_key(settings.env_file, KEY)
    return settings
