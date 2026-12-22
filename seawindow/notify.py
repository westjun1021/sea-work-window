"""알림을 밖으로 보낸다. 웹훅 주소를 넣은 경우에만 동작하고, 실패해도 수집에는 영향을 주지 않는다."""

from __future__ import annotations

import logging

import httpx
from sqlalchemy import select
from sqlalchemy.engine import Engine

from .config import Settings
from .db import alert

log = logging.getLogger(__name__)


def send(engine: Engine, client: httpx.Client, settings: Settings, alert_ids: list[int]) -> int:
    if not settings.webhook_url:
        return 0
    with engine.connect() as conn:
        rows = conn.execute(select(alert.c.title, alert.c.body).where(alert.c.id.in_(alert_ids))).all()
    sent = 0
    for row in rows:
        try:
            response = client.post(settings.webhook_url, json={"content": f"**{row.title}**\n{row.body}".strip()})
            response.raise_for_status()
            sent += 1
        except httpx.HTTPError as error:
            # 주소에 비밀 값이 들어 있으므로 오류 내용 대신 종류만 남긴다
            log.warning("웹훅 알림 실패: %s", type(error).__name__)
    return sent
