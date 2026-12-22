"""알림. 두 가지만 알린다: 작업할 수 있는 시간이 눈에 띄게 바뀌었을 때, 수집이 끊기거나 돌아왔을 때."""

from __future__ import annotations

import json
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.engine import Connection

from . import words
from .catalog import spot as find_spot
from .db import alert, fetch_log, notified_plan, upsert, watch
from .judge import State, Window, ok_hours
from .plan import build_plan, get_work

LOOKAHEAD = timedelta(hours=48)  # 이보다 먼 예보는 자주 흔들려서 알리지 않는다
MIN_CHANGE = 2  # 몇 시간 이상 바뀌어야 알릴지


def check_plans(conn: Connection, now: datetime) -> list[int]:
    """알림을 켜 둔 장소와 작업마다, 마지막으로 알려 준 계획과 지금 계획을 비교한다."""
    created = []
    for row in conn.execute(select(watch.c.spot, watch.c.work_id)).all():
        spot, work = find_spot(row.spot), get_work(conn, row.work_id)
        if spot is None or work is None:
            continue
        plan = build_plan(conn, spot, work, now)
        if plan.is_empty:  # 예보를 못 받은 것이지 날씨가 나빠진 것이 아니다
            continue
        first = plan.hours[0].at
        edge = first + LOOKAHEAD
        current = {t for t in ok_hours(plan.windows) if t < edge}
        unknown = {h.at for h in plan.hours if h.state is State.UNKNOWN}

        memory = _recall(conn, spot.id, work.id)
        if memory is None:  # 처음에는 비교할 것이 없으니 기억만 한다
            _remember(conn, spot.id, work.id, current, edge, now)
            continue

        told, told_edge = memory
        told = {t for t in told if t >= first}
        lost = told - current - unknown
        # 지난번에 살펴본 범위 안에서만 센다. 시간이 흘러 새로 보이게 된 시간대는 '늘어난 것'이 아니다
        gained = {t for t in current - told if t < told_edge}
        if len(lost) < MIN_CHANGE and len(gained) < MIN_CHANGE:
            # 알려 준 내용은 그대로 두고 범위만 넓힌다. 한 시간씩 바뀌는 것이 쌓이면 다음에 걸린다
            _remember(conn, spot.id, work.id, told | {t for t in current if t >= told_edge}, edge, now)
            continue

        near = [w for w in plan.windows if w.start < edge]
        title = f"{spot.name} {work.name}: {_change(len(lost), len(gained))}"
        created.append(_add(conn, now, "plan", f"{spot.id}/{work.id}", title, _outlook(near, now)))
        _remember(conn, spot.id, work.id, current, edge, now)
    return created


def check_sources(conn: Connection, sources: list[str], stale_hours: int, now: datetime) -> list[int]:
    """수집이 끊긴 것을 한 번, 돌아온 것을 한 번 알린다."""
    created = []
    for source in sources:
        first_try = conn.execute(select(func.min(fetch_log.c.started_at)).where(fetch_log.c.source == source)).scalar()
        if first_try is None:
            continue
        last_ok = conn.execute(
            select(func.max(fetch_log.c.started_at)).where(fetch_log.c.source == source, fetch_log.c.ok)
        ).scalar()
        ref = f"source/{source}"
        latest = conn.execute(
            select(alert.c.kind).where(alert.c.ref == ref).order_by(alert.c.id.desc()).limit(1)
        ).scalar()
        is_down = now - (last_ok or first_try) > timedelta(hours=stale_hours)
        if is_down and latest != "source_down":
            title = f"{words.particle(source, '이', '가')} 끊겼어요"
            since = f"마지막으로 받은 때: {words.stamp(last_ok)}" if last_ok else "아직 한 번도 받지 못했어요"
            created.append(_add(conn, now, "source_down", ref, title, f"{since}\n{_last_error(conn, source)}".strip()))
        elif not is_down and latest == "source_down":
            title = f"{words.particle(source, '을', '를')} 다시 받고 있어요"
            created.append(_add(conn, now, "source_up", ref, title, ""))
    return created


def _change(lost: int, gained: int) -> str:
    if lost >= MIN_CHANGE and gained >= MIN_CHANGE:
        return f"작업 가능 시간이 바뀌었어요({lost}시간 줄고 {gained}시간 늘었어요)"
    if lost >= MIN_CHANGE:
        return f"작업 가능 시간이 {lost}시간 줄었어요"
    return f"작업 가능 시간이 {gained}시간 늘었어요"


def _outlook(windows: list[Window], now: datetime) -> str:
    if not windows:
        return "지금 예보로는 이틀 안에 작업할 수 있는 시간이 없어요"
    return "지금 예보로 작업할 수 있는 시간: " + ", ".join(words.span(w, now) for w in windows)


def _last_error(conn: Connection, source: str) -> str:
    message = conn.execute(
        select(fetch_log.c.message)
        .where(fetch_log.c.source == source, ~fetch_log.c.ok)
        .order_by(fetch_log.c.id.desc())
        .limit(1)
    ).scalar()
    return f"이유: {message}" if message else ""


def _recall(conn: Connection, spot: str, work: str) -> tuple[set[datetime], datetime] | None:
    saved = conn.execute(
        select(notified_plan.c.hours).where(notified_plan.c.spot == spot, notified_plan.c.work_id == work)
    ).scalar()
    if saved is None:
        return None
    memory = json.loads(saved)
    return {datetime.fromisoformat(t) for t in memory["ok"]}, datetime.fromisoformat(memory["until"])


def _remember(conn: Connection, spot: str, work: str, hours: set[datetime], edge: datetime, now: datetime) -> None:
    memory = {"ok": sorted(t.isoformat() for t in hours), "until": edge.isoformat()}
    upsert(conn, notified_plan, [{"spot": spot, "work_id": work, "hours": json.dumps(memory), "updated_at": now}])


def _add(conn: Connection, now: datetime, kind: str, ref: str, title: str, body: str) -> int:
    result = conn.execute(alert.insert().values(created_at=now, kind=kind, ref=ref, title=title, body=body))
    return result.inserted_primary_key[0]
