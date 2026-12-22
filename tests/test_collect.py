from datetime import timedelta
from itertools import pairwise

import httpx
import pytest
from conftest import HOUR, NOW
from sqlalchemy import func, select

from seawindow.catalog import AIRPORT, SPOTS, WAVE_MODELS, WIND_MODELS
from seawindow.collect import ACTUAL, LEAD, WAVE, WIND, run_all
from seawindow.db import alert, fetch_log, forecast_run, forecast_value, lead_forecast, observation, upsert
from seawindow.sources import airport, open_meteo
from seawindow.sources.http import SourceError


def count(engine, table) -> int:
    with engine.connect() as conn:
        return conn.execute(select(func.count()).select_from(table)).scalar()


def test_네_가지를_모두_받아_저장한다(engine, client, settings):
    results = run_all(engine, client, settings, NOW)
    assert [(r.source, r.ok) for r in results] == [(WIND, True), (WAVE, True), (ACTUAL, True), (LEAD, True)]
    assert count(engine, forecast_run) == len(SPOTS) * (len(WIND_MODELS) + len(WAVE_MODELS))
    assert count(engine, observation) > 24 * 5
    assert count(engine, lead_forecast) > 24 * 5 * len(WIND_MODELS) * 3 - 1


def test_같은_예보를_다시_받으면_줄이_늘지_않는다(engine, client, settings):
    run_all(engine, client, settings, NOW)
    before = [count(engine, t) for t in (forecast_run, forecast_value, observation, lead_forecast)]
    run_all(engine, client, settings, NOW + timedelta(minutes=10))
    assert [count(engine, t) for t in (forecast_run, forecast_value, observation, lead_forecast)] == before
    with engine.connect() as conn:  # 대신 '마지막으로 확인한 시각'이 바뀐다
        assert conn.execute(select(func.min(forecast_run.c.last_seen_at))).scalar() == NOW + timedelta(minutes=10)


def test_예보가_바뀌면_새_회차로_쌓는다(engine, client, weather, settings):
    run_all(engine, client, settings, NOW)
    before = count(engine, forecast_run)
    weather.wind = lambda model, t: 7.0 if model == "gfs_seamless" else 5.0
    run_all(engine, client, settings, NOW + HOUR)
    assert count(engine, forecast_run) == before + len(SPOTS)  # GFS만 장소마다 한 회차씩


def test_한_곳이_고장_나도_나머지는_받는다(engine, client, weather, settings):
    weather.broken["marine-api"] = 503
    results = {r.source: r for r in run_all(engine, client, settings, NOW)}
    assert not results[WAVE].ok and "503" in results[WAVE].message
    assert results[WIND].ok and results[ACTUAL].ok and results[LEAD].ok
    with engine.connect() as conn:
        saved = conn.execute(select(fetch_log.c.ok).where(fetch_log.c.source == WAVE)).scalar()
    assert saved is False


def test_연결이_끊겨도_죽지_않는다(engine, client, weather, settings):
    weather.broken = {h: httpx.ConnectError("no route") for h in ("api", "marine", "previous", "aviation", "mesonet")}
    assert not any(r.ok for r in run_all(engine, client, settings, NOW))


def test_잠깐의_오류는_다시_시도한다(client, weather):
    seen = []

    def flaky(request):
        seen.append(request)
        return httpx.Response(502) if len(seen) < 3 else weather(request)

    client._transport = httpx.MockTransport(flaky)
    assert open_meteo.fetch_wave(client, SPOTS)
    assert len(seen) == 3


def test_고칠_수_없는_오류는_한_번만_시도한다(client, weather):
    weather.broken["api"] = 400
    with pytest.raises(SourceError, match="400"):
        open_meteo.fetch_wind(client, SPOTS)
    assert len(weather.calls) == 1


def test_단위가_바뀌면_저장하지_않고_멈춘다(client, weather):
    weather.wind_unit = "km/h"  # 15km/h를 15m/s로 읽으면 판정이 완전히 틀어진다
    with pytest.raises(SourceError, match="단위"):
        open_meteo.fetch_wind(client, SPOTS)


def test_통째로_비어_온_모델은_뺀다(client, weather):
    weather.wind = lambda model, t: None if model == "ukmo_seamless" else 5.0
    models = {s.model for s in open_meteo.fetch_wind(client, SPOTS)}
    assert models == set(WIND_MODELS) - {"ukmo_seamless"}


def test_관측은_노트를_미터로_바꾸고_빈_값은_건너뛴다(client, weather):
    top = NOW.replace(minute=0)
    weather.actual_knots = lambda t: None if t == top else 20
    found = airport.fetch_recent(client, AIRPORT, hours=3)
    assert [o.wind for o in found] == [10.29, 10.29]
    assert all(o.observed_at != top for o in found)


def test_꺼져_있던_동안의_관측을_메운다(engine, client, weather, settings):
    run_all(engine, client, settings, NOW)
    later = NOW + timedelta(days=4)
    weather.now = later
    run_all(engine, client, settings, later)
    with engine.connect() as conn:
        times = conn.execute(select(observation.c.observed_at).order_by(observation.c.observed_at)).scalars().all()
    gaps = {b - a for a, b in pairwise(times)}
    assert gaps == {HOUR}


def test_수집이_끊기면_한_번만_알리고_돌아오면_알린다(engine, client, weather, settings):
    run_all(engine, client, settings, NOW)
    weather.broken["marine-api"] = 500
    for hours in range(1, 7):
        run_all(engine, client, settings, NOW + HOUR * hours)
    weather.broken.clear()
    run_all(engine, client, settings, NOW + HOUR * 7)
    with engine.connect() as conn:
        rows = conn.execute(
            select(alert.c.kind, alert.c.title, alert.c.body)
            .where(alert.c.ref == f"source/{WAVE}")
            .order_by(alert.c.id)
        ).all()
    assert [r.kind for r in rows] == ["source_down", "source_up"]
    assert rows[0].title == "파고 예보가 끊겼어요"
    assert "500" in rows[0].body


def test_시간대_없는_시각은_저장을_거부한다(engine):
    from sqlalchemy.exc import StatementError

    with pytest.raises(StatementError), engine.begin() as conn:
        upsert(
            conn, observation, [{"station": "X", "observed_at": NOW.replace(tzinfo=None), "wind": 1.0, "gust": None}]
        )
