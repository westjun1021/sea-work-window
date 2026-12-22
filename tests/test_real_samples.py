"""실제 서비스가 보낸 응답을 읽을 수 있는지 본다.

samples/open_meteo.json은 2026-12-22에 받은 응답을 네 시간만 잘라 둔 것이다(Open-Meteo, CC BY 4.0).
"""

import json
from datetime import UTC, date, datetime
from pathlib import Path

import httpx
import pytest

from seawindow.catalog import AIRPORT, SPOTS, WAVE_MODELS, WIND_MODELS
from seawindow.sources import airport, open_meteo
from seawindow.sources.http import new_client

SAVED = json.loads((Path(__file__).parent / "samples" / "open_meteo.json").read_text(encoding="utf-8"))
METAR = [
    {
        "icaoId": "RKPK",
        "receiptTime": "2026-12-22T10:04:27.909Z",
        "obsTime": 1797933600,
        "reportTime": "2026-12-22T10:00:00.000Z",
        "temp": 5,
        "wdir": 290,
        "wspd": 1,
        "metarType": "METAR",
        "rawOb": "METAR RKPK 221000Z 29001KT CAVOK 05/M03 Q1031",
    }
]
HISTORY = "station,valid,sknt,gust\nRKPK,2026-12-20 03:00,9.00,\nRKPK,2026-12-20 04:00,8.00,\n"

ANSWERS = {
    "api.open-meteo.com": lambda: httpx.Response(200, json=SAVED["forecast"]),
    "marine-api.open-meteo.com": lambda: httpx.Response(200, json=SAVED["marine"]),
    "previous-runs-api.open-meteo.com": lambda: httpx.Response(200, json=SAVED["lead"]),
    "aviationweather.gov": lambda: httpx.Response(200, json=METAR),
    "mesonet.agron.iastate.edu": lambda: httpx.Response(200, text=HISTORY),
}


@pytest.fixture
def real():
    with new_client(httpx.MockTransport(lambda request: ANSWERS[request.url.host]())) as made:
        yield made


def test_바람과_돌풍(real):
    found = {s.model: s.points for s in open_meteo.fetch_wind(real, SPOTS[:1])}
    assert found.keys() == WIND_MODELS.keys()
    first = found["ecmwf_ifs"][0]
    assert (first.valid_at, first.wind, first.gust) == (datetime(2026, 12, 25, 5, tzinfo=UTC), 4.61, 10.6)


def test_일본_예보는_먼저_끝나고_돌풍이_없다(real):
    found = {s.model: s.points for s in open_meteo.fetch_wind(real, SPOTS[:1])}
    assert [(p.valid_at.hour, p.wind, p.gust) for p in found["jma_msm"]] == [(5, 6.57, None), (6, 6.52, None)]
    assert len(found["ecmwf_ifs"]) == 4


def test_파고(real):
    found = {s.model: [p.wave for p in s.points] for s in open_meteo.fetch_wave(real, SPOTS[:1])}
    assert found.keys() == WAVE_MODELS.keys()
    assert found["gwam"] == [1.2, 1.38, 1.36, 1.36]


def test_지난_예보(real):
    found = open_meteo.fetch_lead(real, AIRPORT, date(2026, 12, 20), date(2026, 12, 20))
    assert len(found) == 4 * (5 * 3 - 1)  # 일본만 사흘 전 예보가 없다
    assert ("jma_msm", 3) not in {(v.model, v.lead_day) for v in found}
    day_before = next(v for v in found if v.model == "ukmo_seamless" and v.lead_day == 1)
    assert day_before.wind == 2.4


def test_공항_관측(real):
    [latest] = airport.fetch_recent(real, AIRPORT)
    assert (latest.observed_at, latest.wind, latest.gust) == (datetime(2026, 12, 22, 10, tzinfo=UTC), 0.51, None)
    past = airport.fetch_history(real, AIRPORT, date(2026, 12, 20), date(2026, 12, 20))
    assert [(o.observed_at.hour, o.wind) for o in past] == [(3, 4.63), (4, 4.12)]
