"""저장된 예보를 꺼내 장소와 작업에 맞는 시간표를 만든다."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.engine import Connection

from .catalog import Spot
from .config import KST
from .db import forecast_run, forecast_value, work_type
from .judge import HOUR, Factor, Hour, Limits, State, Window, find_windows, judge_hour
from .sun import daylight

HORIZON = 72
TOO_OLD = timedelta(hours=12)  # 이보다 오래 확인하지 못한 예보는 없는 것으로 친다


@dataclass(frozen=True)
class Work:
    id: str
    name: str
    limits: Limits
    min_hours: int
    day_only: bool
    basis: str
    preset: bool


@dataclass(frozen=True)
class Plan:
    spot: Spot
    work: Work
    now: datetime
    day_only: bool
    hours: list[Hour]
    windows: list[Window]
    seen_at: datetime | None  # 예보를 마지막으로 확인한 시각

    @property
    def current(self) -> Window | None:
        return next((w for w in self.windows if w.start <= self.now < w.end), None)

    @property
    def upcoming(self) -> Window | None:
        return next((w for w in self.windows if w.start > self.now), None)

    @property
    def total_hours(self) -> int:
        return sum(w.hours for w in self.windows)

    @property
    def usual_blocker(self) -> Factor | None:
        """작업을 가장 자주 막는 조건. 가능한 시간이 하나도 없을 때 이유로 보여 준다."""
        blockers = [h.blocker for h in self.hours if h.blocker]
        if not blockers:
            return None
        kind, _ = Counter(b.kind for b in blockers).most_common(1)[0]
        return max((b for b in blockers if b.kind == kind), key=lambda b: b.highest or 0)

    @property
    def is_empty(self) -> bool:
        return all(h.state is State.UNKNOWN for h in self.hours)


def list_works(conn: Connection) -> list[Work]:
    rows = conn.execute(select(work_type).order_by(work_type.c.preset.desc(), work_type.c.position, work_type.c.name))
    return [
        Work(r.id, r.name, Limits(r.wind, r.gust, r.wave), r.min_hours, r.day_only, r.basis, r.preset) for r in rows
    ]


def get_work(conn: Connection, work_id: str) -> Work | None:
    return next((w for w in list_works(conn) if w.id == work_id), None)


def build_plan(
    conn: Connection, spot: Spot, work: Work, now: datetime, *, horizon: int = HORIZON, day_only: bool | None = None
) -> Plan:
    first = now.replace(minute=0, second=0, microsecond=0)
    forecasts, seen_at = load_forecasts(conn, spot.id, first, first + HOUR * horizon, now - TOO_OLD)
    day_only = work.day_only if day_only is None else day_only
    hours = [
        judge_hour(at, work.limits, forecasts, is_daytime(at, spot))
        for at in (first + HOUR * i for i in range(horizon))
    ]
    windows = find_windows(hours, min_hours=work.min_hours, day_only=day_only)
    return Plan(spot, work, now, day_only, hours, windows, seen_at)


def is_daytime(at: datetime, spot: Spot) -> bool:
    """그 한 시간의 절반 이상이 해 떠 있는 시간인지."""
    middle = at + timedelta(minutes=30)
    sunrise, sunset = daylight(at.astimezone(KST).date(), spot.lat, spot.lon)
    return sunrise <= middle <= sunset


def load_forecasts(
    conn: Connection, spot_id: str, start: datetime, end: datetime, seen_after: datetime
) -> tuple[dict[str, dict[str, dict[datetime, float]]], datetime | None]:
    """모델마다 가장 최근 회차만 골라 {조건: {모델: {시각: 값}}}으로 돌려준다."""
    newest = (
        select(func.max(forecast_run.c.id))
        .where(forecast_run.c.spot == spot_id)
        .group_by(forecast_run.c.kind, forecast_run.c.model)
    )
    rows = conn.execute(
        select(
            forecast_run.c.model,
            forecast_run.c.last_seen_at,
            forecast_value.c.valid_at,
            forecast_value.c.wind,
            forecast_value.c.gust,
            forecast_value.c.wave,
        )
        .join(forecast_value, forecast_value.c.run_id == forecast_run.c.id)
        .where(
            forecast_run.c.id.in_(newest),
            forecast_run.c.last_seen_at >= seen_after,
            forecast_value.c.valid_at.between(start, end),
        )
    )
    found: dict[str, dict[str, dict[datetime, float]]] = defaultdict(lambda: defaultdict(dict))
    seen_at = None
    for row in rows:
        seen_at = max(seen_at or row.last_seen_at, row.last_seen_at)
        gust = row.gust
        if gust is not None and row.wind is not None:
            # 돌풍은 평균풍속보다 약할 수 없다. 그런데 미국 예보는 바람과 돌풍의 격자 크기가 달라 자주 거꾸로 온다
            gust = max(gust, row.wind)
        for kind, value in (("wind", row.wind), ("gust", gust), ("wave", row.wave)):
            if value is not None:
                found[kind][row.model][row.valid_at] = value
    return found, seen_at
