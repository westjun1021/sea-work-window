"""표 정의와 저장 도우미. 같은 코드가 내 컴퓨터(SQLite)와 서버(PostgreSQL)에서 돈다."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    create_engine,
    event,
    select,
    text,
)
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.engine import Connection, Engine, make_url
from sqlalchemy.types import TypeDecorator

from .catalog import PRESETS, SPOTS


class UtcDateTime(TypeDecorator):
    """항상 UTC로 저장하고, 꺼낼 때 시간대를 붙여 돌려준다. SQLite는 시간대를 저장하지 못해서 필요하다."""

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect):
        if value is None:
            return None
        if value.tzinfo is None:
            raise ValueError("시간대가 없는 시각은 저장하지 않는다")
        value = value.astimezone(UTC)
        return value.replace(tzinfo=None) if dialect.name == "sqlite" else value

    def process_result_value(self, value: datetime | None, dialect):
        if value is None:
            return None
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


meta = MetaData()

# 예보는 덮어쓰지 않고 바뀔 때마다 새 회차로 쌓는다. 그래야 '예보가 어떻게 바뀌었나'를 나중에 볼 수 있다.
forecast_run = Table(
    "forecast_run",
    meta,
    Column("id", Integer, primary_key=True),
    Column("spot", String(32), nullable=False),
    Column("kind", String(8), nullable=False),  # wind | wave
    Column("model", String(40), nullable=False),
    Column("fetched_at", UtcDateTime, nullable=False),
    Column("last_seen_at", UtcDateTime, nullable=False),  # 같은 내용을 마지막으로 다시 받은 시각
    Column("content_hash", String(64), nullable=False),
    Index("ix_forecast_run_latest", "spot", "kind", "model", "id"),
)

forecast_value = Table(
    "forecast_value",
    meta,
    Column("run_id", ForeignKey("forecast_run.id", ondelete="CASCADE"), primary_key=True),
    Column("valid_at", UtcDateTime, primary_key=True),
    Column("wind", Float),
    Column("gust", Float),
    Column("wave", Float),
)

observation = Table(
    "observation",
    meta,
    Column("station", String(8), primary_key=True),
    Column("observed_at", UtcDateTime, primary_key=True),
    Column("wind", Float, nullable=False),
    Column("gust", Float),
)

# 관측소 지점의 '며칠 전에 나온 예보'. 채점은 이 표와 observation을 맞붙여서 한다.
lead_forecast = Table(
    "lead_forecast",
    meta,
    Column("station", String(8), primary_key=True),
    Column("model", String(40), primary_key=True),
    Column("lead_day", Integer, primary_key=True),
    Column("valid_at", UtcDateTime, primary_key=True),
    Column("wind", Float, nullable=False),
    Index("ix_lead_forecast_time", "station", "lead_day", "valid_at"),
)

work_type = Table(
    "work_type",
    meta,
    Column("id", String(40), primary_key=True),
    Column("name", String(40), nullable=False),
    Column("wind", Float),
    Column("gust", Float),
    Column("wave", Float),
    Column("min_hours", Integer, nullable=False, default=2),
    Column("day_only", Boolean, nullable=False, default=False),
    Column("basis", Text, nullable=False, default=""),
    Column("preset", Boolean, nullable=False, default=False),
    Column("position", Integer, nullable=False, default=100),
)

watch = Table(
    "watch",
    meta,
    Column("spot", String(32), primary_key=True),
    Column("work_id", String(40), primary_key=True),
)

# 마지막으로 '알려 준' 계획. 직전 회차가 아니라 이것과 비교해야 조금씩 바뀌는 예보도 놓치지 않는다.
notified_plan = Table(
    "notified_plan",
    meta,
    Column("spot", String(32), primary_key=True),
    Column("work_id", String(40), primary_key=True),
    Column("hours", Text, nullable=False),  # 가능한 시각 목록(JSON)
    Column("updated_at", UtcDateTime, nullable=False),
)

alert = Table(
    "alert",
    meta,
    Column("id", Integer, primary_key=True),
    Column("created_at", UtcDateTime, nullable=False),
    Column("kind", String(16), nullable=False),  # plan | source_down | source_up
    Column("ref", String(80), nullable=False),  # 장소/작업 또는 수집원 이름
    Column("title", String(120), nullable=False),
    Column("body", Text, nullable=False, default=""),
    Index("ix_alert_ref", "ref", "id"),
)

fetch_log = Table(
    "fetch_log",
    meta,
    Column("id", Integer, primary_key=True),
    Column("source", String(40), nullable=False),
    Column("started_at", UtcDateTime, nullable=False),
    Column("ok", Boolean, nullable=False),
    Column("elapsed_ms", Integer, nullable=False),
    Column("rows", Integer, nullable=False, default=0),
    Column("message", Text, nullable=False, default=""),
    Index("ix_fetch_log_source", "source", "started_at"),
)


def connect(url: str) -> Engine:
    """엔진을 만들고, 표가 없으면 만든 뒤 기본 작업 기준을 채운다."""
    parsed = make_url(url)
    is_sqlite = parsed.get_backend_name() == "sqlite"
    if is_sqlite and parsed.database and parsed.database != ":memory:":
        Path(parsed.database).parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(parsed, pool_pre_ping=not is_sqlite)
    if is_sqlite:

        @event.listens_for(engine, "connect")
        def _pragmas(raw, _record):
            # WAL: 수집이 쓰는 동안에도 화면이 읽을 수 있다
            raw.execute("PRAGMA journal_mode=WAL")
            raw.execute("PRAGMA busy_timeout=10000")
            raw.execute("PRAGMA foreign_keys=ON")

    with engine.begin() as conn:
        if not is_sqlite:
            # 서버에서는 수집기와 화면이 동시에 켜진다. 표를 만드는 일은 한 번에 하나씩 하게 줄을 세운다
            conn.execute(text("SELECT pg_advisory_xact_lock(8420)"))
        meta.create_all(conn)
        _seed(conn)
    return engine


def _seed(conn: Connection) -> None:
    first_time = conn.execute(select(work_type.c.id).limit(1)).first() is None
    upsert(
        conn,
        work_type,
        [
            {
                "id": p.id,
                "name": p.name,
                "wind": p.wind,
                "gust": p.gust,
                "wave": p.wave,
                "min_hours": 2,
                "day_only": False,
                "basis": p.basis,
                "preset": True,
                "position": i,
            }
            for i, p in enumerate(PRESETS)
        ],
    )
    if first_time:
        upsert(conn, watch, [{"spot": SPOTS[0].id, "work_id": PRESETS[0].id}])


def upsert(conn: Connection, table: Table, rows: Iterable[dict]) -> int:
    """있으면 고치고 없으면 넣는다. 같은 데이터를 두 번 받아도 줄이 늘지 않는다."""
    rows = list(rows)
    if not rows:
        return 0
    dialect = postgresql if conn.dialect.name == "postgresql" else sqlite
    keys = [c.name for c in table.primary_key]
    stmt = dialect.insert(table)
    others = {name: stmt.excluded[name] for name in rows[0] if name not in keys}
    stmt = (
        stmt.on_conflict_do_update(index_elements=keys, set_=others)
        if others
        else stmt.on_conflict_do_nothing(index_elements=keys)
    )
    conn.execute(stmt, rows)
    return len(rows)
