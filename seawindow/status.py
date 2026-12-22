"""수집이 잘 되고 있는지. 상태 화면, 건강 검사(/healthz), 모니터링(/metrics)이 같은 계산을 쓴다."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import case, func, select
from sqlalchemy.engine import Connection

from .db import fetch_log, forecast_value, lead_forecast, observation


@dataclass(frozen=True)
class SourceStatus:
    name: str
    last_ok: datetime | None
    last_try: datetime | None
    failures: int  # 마지막 성공 뒤로 이어진 실패 횟수
    tries_today: int  # 최근 24시간
    ok_today: int
    elapsed_ms: int | None  # 마지막 시도에 걸린 시간
    message: str
    down: bool

    @property
    def label(self) -> str:
        if self.last_try is None:
            return "대기"
        if self.down:
            return "끊김"
        return "재시도 중" if self.failures else "정상"


def list_status(conn: Connection, names: list[str], now: datetime, stale_hours: int) -> list[SourceStatus]:
    log = fetch_log.c
    found = []
    for name in names:
        last_ok = conn.execute(select(func.max(log.started_at)).where(log.source == name, log.ok)).scalar()
        failures = select(func.count()).where(log.source == name, ~log.ok)
        if last_ok:
            failures = failures.where(log.started_at > last_ok)
        today = conn.execute(
            select(
                func.count().label("tries"), func.coalesce(func.sum(case((log.ok, 1), else_=0)), 0).label("ok")
            ).where(log.source == name, log.started_at > now - timedelta(days=1))
        ).one()
        latest = conn.execute(select(fetch_log).where(log.source == name).order_by(log.id.desc()).limit(1)).first()
        found.append(
            SourceStatus(
                name=name,
                last_ok=last_ok,
                last_try=latest.started_at if latest else None,
                failures=conn.execute(failures).scalar(),
                tries_today=today.tries,
                ok_today=today.ok,
                elapsed_ms=latest.elapsed_ms if latest else None,
                message=latest.message if latest and not latest.ok else "",
                down=latest is not None and (last_ok is None or now - last_ok > timedelta(hours=stale_hours)),
            )
        )
    return found


def count_rows(conn: Connection) -> dict[str, int]:
    tables = {"예보값": forecast_value, "지난 예보": lead_forecast, "관측": observation}
    return {name: conn.execute(select(func.count()).select_from(t)).scalar() for name, t in tables.items()}
