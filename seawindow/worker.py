"""정해진 간격으로 수집을 돌린다."""

from __future__ import annotations

import logging
import threading
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.engine import Engine

from .collect import run_all, sources
from .config import Settings
from .db import fetch_log
from .sources.http import new_client

log = logging.getLogger(__name__)

CHECK_EVERY = 20  # 초. 짧게 자고 시계를 다시 본다. 노트북이 절전에서 깨어나면 밀린 수집을 바로 시작한다
RETRY_AFTER = timedelta(minutes=10)  # 실패한 자료는 다음 차례까지 기다리지 않고 그것만 다시 받는다


class Worker(threading.Thread):
    def __init__(self, engine: Engine, settings: Settings) -> None:
        super().__init__(name="collector", daemon=True)
        self.engine, self.settings = engine, settings
        self._bell = threading.Event()  # 기다리는 수집기를 깨운다
        self._stopped = False

    def run(self) -> None:
        with new_client() as client:
            due = self.first_due()
            failed: set[str] = set()
            while not self._stopped:
                now = datetime.now(UTC)
                if now >= due:
                    failed = self._collect(client, now)
                    due, retry = now + timedelta(minutes=self.settings.collect_minutes), now + RETRY_AFTER
                elif failed and now >= retry:
                    failed = self._collect(client, now, failed)
                    retry = now + RETRY_AFTER
                if self._bell.wait(CHECK_EVERY):
                    self._bell.clear()
                    due = datetime.now(UTC)

    def hurry(self) -> None:
        """차례를 기다리지 않고 바로 수집한다. 인증키를 새로 넣었을 때 쓴다."""
        self._bell.set()

    def stop(self) -> None:
        self._stopped = True
        self._bell.set()

    def first_due(self) -> datetime:
        """다시 켰을 때 방금 받은 것을 또 받지 않는다. 아직 한 번도 못 받은 자료가 있으면 바로 받는다."""
        now = datetime.now(UTC)
        with self.engine.connect() as conn:
            last = dict(
                conn.execute(
                    select(fetch_log.c.source, func.max(fetch_log.c.started_at))
                    .where(fetch_log.c.ok)
                    .group_by(fetch_log.c.source)
                ).all()
            )
        if any(source not in last for source in sources(self.settings)):
            return now
        return max(last.values()) + timedelta(minutes=self.settings.collect_minutes)

    def _collect(self, client, now: datetime, only: set[str] | None = None) -> set[str]:
        """실패한 자료의 이름을 돌려준다."""
        try:
            results = run_all(self.engine, client, self.settings, now, only)
        except Exception:  # 수집기가 죽으면 아무도 모르게 멈춘다. 기록하고 계속 돈다
            log.exception("수집 중 예상하지 못한 오류")
            return only or set(sources(self.settings))
        return {r.source for r in results if not r.ok}
