"""수집. 자료를 하나씩 차례로 받고, 하나가 실패해도 나머지는 계속한다. 결과는 성공이든 실패든 모두 기록한다."""

from __future__ import annotations

import hashlib
import logging
import time
from collections.abc import Callable, Collection
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import httpx
from sqlalchemy import delete, func, select
from sqlalchemy.engine import Connection, Engine

from . import alerts, notify
from .catalog import AIRPORT, GADEOK, KMA, LEAD_DAYS, SPOTS, STATIONS, Station
from .config import KST, Settings
from .db import fetch_log, forecast_run, forecast_value, lead_forecast, observation, upsert
from .sources import airport, kma, open_meteo, tide
from .sources.open_meteo import Point, Series

log = logging.getLogger(__name__)

WIND, WAVE, ACTUAL, LEAD = "바람 예보", "파고 예보", "공항 관측", "지난 예보"
KOREA, SEA = "기상청 예보", "가덕도 관측"  # 인증키가 있어야 받는다

RECENT_HOURS = 30  # 공항 관측 API로 한 번에 받는 범위. 이보다 오래 비었으면 기록 보관소에서 채운다


@dataclass(frozen=True)
class Result:
    source: str
    ok: bool
    rows: int
    elapsed_ms: int
    message: str = ""


def sources(settings: Settings) -> list[str]:
    return [WIND, WAVE, ACTUAL, LEAD] + ([KOREA, SEA] if settings.data_key() else [])


def known_sources(conn: Connection, settings: Settings) -> list[str]:
    """직접 받는 자료에 모아 온 자료를 더한다. 공개 서버는 인증키를 두지 않고, 다른 곳에서 받아 둔 것을 쓴다."""
    logged = set(conn.execute(select(fetch_log.c.source).distinct()).scalars())
    return [s for s in (WIND, WAVE, ACTUAL, LEAD, KOREA, SEA) if s in logged or s in sources(settings)]


def run_all(
    engine: Engine,
    client: httpx.Client,
    settings: Settings,
    now: datetime | None = None,
    only: Collection[str] | None = None,
) -> list[Result]:
    """only를 주면 그 자료만 받는다. 실패한 것만 다시 시도할 때 쓴다."""
    now = now or datetime.now(UTC)
    key = settings.data_key()
    jobs: dict[str, Callable[[], int]] = {
        WIND: lambda: _save_series(engine, open_meteo.fetch_wind(client, SPOTS), now),
        WAVE: lambda: _save_series(engine, open_meteo.fetch_wave(client, SPOTS), now),
        ACTUAL: lambda: _collect_actual(engine, client, settings, now),
        LEAD: lambda: _collect_lead(engine, client, settings, now),
        KOREA: lambda: _collect_korea(engine, client, key, now),
        SEA: lambda: _collect_sea(engine, client, key, settings, now),
    }
    wanted = [s for s in sources(settings) if only is None or s in only]
    results = [_run(engine, source, jobs[source], now) for source in wanted]
    with engine.begin() as conn:
        created = alerts.check_sources(conn, sources(settings), settings.stale_hours, now)
        created += alerts.check_plans(conn, now)
        _forget_old(conn, now - timedelta(days=settings.keep_days))
    if created:
        notify.send(engine, client, settings, created)
    return results


def _run(engine: Engine, source: str, job: Callable[[], int], now: datetime) -> Result:
    started = time.monotonic()
    try:
        rows, ok, message = job(), True, ""
    except Exception as error:  # 한 곳의 문제로 나머지 수집이 멈추면 안 된다
        rows, ok, message = 0, False, str(error) or type(error).__name__
        log.warning("%s 실패: %s", source, message)
        log.debug("자세한 오류", exc_info=True)
    elapsed = round((time.monotonic() - started) * 1000)
    with engine.begin() as conn:
        conn.execute(
            fetch_log.insert().values(
                source=source, started_at=now, ok=ok, elapsed_ms=elapsed, rows=rows, message=message[:500]
            )
        )
    if ok:
        log.info("%s %d줄, %dms", source, rows, elapsed)
    return Result(source, ok, rows, elapsed, message)


def _save_series(engine: Engine, series: list[Series], now: datetime) -> int:
    """바뀐 예보만 새 회차로 저장한다. 모델은 하루 2~4번만 갱신돼서 매번 저장하면 같은 줄이 계속 쌓인다."""
    if not series:
        raise RuntimeError("모든 모델이 비어 있음")
    saved = 0
    with engine.begin() as conn:
        for item in series:
            digest = _fingerprint(item)
            last = conn.execute(
                select(forecast_run.c.id, forecast_run.c.content_hash)
                .where(
                    forecast_run.c.spot == item.spot,
                    forecast_run.c.kind == item.kind,
                    forecast_run.c.model == item.model,
                )
                .order_by(forecast_run.c.id.desc())
                .limit(1)
            ).first()
            if last and last.content_hash == digest:
                conn.execute(forecast_run.update().where(forecast_run.c.id == last.id).values(last_seen_at=now))
                continue
            run_id = conn.execute(
                forecast_run.insert().values(
                    spot=item.spot,
                    kind=item.kind,
                    model=item.model,
                    fetched_at=now,
                    last_seen_at=now,
                    content_hash=digest,
                )
            ).inserted_primary_key[0]
            saved += upsert(
                conn,
                forecast_value,
                [
                    {"run_id": run_id, "valid_at": p.valid_at, "wind": p.wind, "gust": p.gust, "wave": p.wave}
                    for p in item.points
                ],
            )
    return saved


def _fingerprint(series: Series) -> str:
    text = "|".join(f"{p.valid_at:%Y%m%d%H},{p.wind},{p.gust},{p.wave}" for p in series.points)
    return hashlib.sha256(text.encode()).hexdigest()


def _collect_actual(engine: Engine, client: httpx.Client, settings: Settings, now: datetime) -> int:
    """컴퓨터가 꺼져 있던 동안의 빈 구간도 스스로 메운다."""
    last = _last_observed(engine, AIRPORT)
    found = []
    if last is None or now - last > timedelta(hours=RECENT_HOURS - 2):
        start = last or now - timedelta(days=settings.backfill_days)
        found += airport.fetch_history(client, AIRPORT, start.date(), now.date())
    found += airport.fetch_recent(client, AIRPORT, RECENT_HOURS)
    # 같은 시각이 양쪽에 있으면 나중 것(최근 관측)을 쓴다
    rows = {o.observed_at: o for o in found}
    return _save_observed(engine, AIRPORT, list(rows.values()))


def _collect_sea(engine: Engine, client: httpx.Client, key: str, settings: Settings, now: datetime) -> int:
    """하루씩 받아 바로 저장한다. 처음에는 90일 치라 오래 걸리는데, 중간에 꺼도 이어서 받는다."""
    today = now.astimezone(KST).date()
    last = _last_observed(engine, GADEOK)
    day = last.astimezone(KST).date() if last else today - timedelta(days=settings.backfill_days)
    saved = 0
    while day <= today:
        saved += _save_observed(engine, GADEOK, tide.fetch_day(client, key, GADEOK, day))
        day += timedelta(days=1)
    if not saved:
        raise RuntimeError("관측이 비어 있음")
    return saved


def _last_observed(engine: Engine, station: Station) -> datetime | None:
    with engine.connect() as conn:
        return conn.execute(
            select(func.max(observation.c.observed_at)).where(observation.c.station == station.id)
        ).scalar()


def _save_observed(engine: Engine, station: Station, found: list[airport.Observed]) -> int:
    rows = [{"station": station.id, "observed_at": o.observed_at, "wind": o.wind, "gust": o.gust} for o in found]
    with engine.begin() as conn:
        return upsert(conn, observation, rows)


def _collect_lead(engine: Engine, client: httpx.Client, settings: Settings, now: datetime) -> int:
    return sum(
        _collect_lead_at(engine, client, station, settings, now)
        for station in (STATIONS if settings.data_key() else (AIRPORT,))
    )


def _collect_lead_at(engine: Engine, client: httpx.Client, station: Station, settings: Settings, now: datetime) -> int:
    with engine.connect() as conn:
        last = conn.execute(
            select(func.max(lead_forecast.c.valid_at)).where(
                lead_forecast.c.station == station.id, lead_forecast.c.model != KMA
            )
        ).scalar()
    # 가장 최근 이틀은 모델이 갱신되며 바뀔 수 있어 다시 받는다
    start = (last - timedelta(days=2)) if last else (now - timedelta(days=settings.backfill_days))
    values = open_meteo.fetch_lead(client, station, min(start, now).date(), now.date())
    if not values:
        raise RuntimeError("지난 예보가 비어 있음")
    return _save_lead(engine, station, [(v.model, v.lead_day, v.valid_at, v.wind) for v in values])


def _save_lead(engine: Engine, station: Station, values: list[tuple[str, int, datetime, float]]) -> int:
    rows = [
        {"station": station.id, "model": model, "lead_day": lead_day, "valid_at": valid_at, "wind": wind}
        for model, lead_day, valid_at, wind in values
    ]
    with engine.begin() as conn:
        return upsert(conn, lead_forecast, rows)


def _collect_korea(engine: Engine, client: httpx.Client, key: str, now: datetime) -> int:
    issues: dict[tuple[int, int], kma.Issue] = {}  # 가까운 장소는 같은 격자를 쓴다

    def issue_at(place) -> kma.Issue:
        grid = kma.to_grid(place.lat, place.lon)
        if grid not in issues:
            issues[grid] = kma.fetch_issue(client, key, grid, now)
        return issues[grid]

    series = []
    for place in SPOTS:
        points = issue_at(place).points
        winds = tuple(Point(p.valid_at, wind=p.wind) for p in points if p.wind is not None)
        waves = tuple(Point(p.valid_at, wave=p.wave) for p in points if p.wave is not None)
        series += [Series(place.id, kind, KMA, found) for kind, found in (("wind", winds), ("wave", waves)) if found]
    saved = _save_series(engine, series, now)

    # 기상청은 지난 예보를 주지 않는다. 발표할 때마다 '며칠 뒤의 예보'를 적어 두었다가 그날이 오면 채점한다.
    # 나중 발표가 앞선 발표를 덮어써서, 하루 전 자리에는 24시간 넘게 앞선 것 중 가장 최근 예보가 남는다
    for station in STATIONS:
        issue = issue_at(station)
        values = [
            (KMA, lead_day, p.valid_at, p.wind)
            for p in issue.points
            for lead_day in LEAD_DAYS
            if p.wind is not None and p.valid_at - issue.issued_at >= timedelta(days=lead_day)
        ]
        saved += _save_lead(engine, station, values)
    return saved


def _forget_old(conn, before: datetime) -> None:
    old = select(forecast_run.c.id).where(forecast_run.c.last_seen_at < before)
    conn.execute(delete(forecast_value).where(forecast_value.c.run_id.in_(old)))
    conn.execute(delete(forecast_run).where(forecast_run.c.last_seen_at < before))
    conn.execute(delete(fetch_log).where(fetch_log.c.started_at < before))
