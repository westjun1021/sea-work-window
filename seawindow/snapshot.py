"""모은 자료를 파일 하나로 내보내고, 빈 서버는 켜질 때 그것으로 시작한다.

무료 서버는 잠들 때마다 디스크가 지워진다.
그때마다 90일 치를 다시 받는 대신, 한 시간마다 따로 모아 둔 자료를 내려받는다.
"""

from __future__ import annotations

import gzip
import logging
import sqlite3
from contextlib import closing
from pathlib import Path

import httpx
from sqlalchemy import text
from sqlalchemy.engine import Engine, make_url

from .config import Settings
from .sources.http import SourceError, fetch

log = logging.getLogger(__name__)


def save(engine: Engine, out: Path) -> int:
    """지금 자료를 압축한 파일 하나로 내보내고 크기를 돌려준다. SQLite에서만 쓴다."""
    copy = out.with_name(out.name + ".tmp")
    copy.unlink(missing_ok=True)
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        conn.execute(text("VACUUM INTO :path"), {"path": str(copy)})  # 쓰는 중에도 온전한 사본을 만든다
    out.write_bytes(gzip.compress(copy.read_bytes(), 6))
    copy.unlink()
    return out.stat().st_size


def restore(client: httpx.Client, settings: Settings) -> bool:
    """자료가 하나도 없을 때만 내려받는다. 실패해도 처음부터 모으면 되므로 기록만 남긴다."""
    url = make_url(settings.database_url)
    if not settings.seed_url or url.get_backend_name() != "sqlite" or not url.database:
        return False
    path = Path(url.database)
    if path.exists():
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    draft = path.with_name(path.name + ".new")
    try:
        draft.write_bytes(gzip.decompress(fetch(client, settings.seed_url, {}).content))
        if not _is_sound(draft):
            raise SourceError("내려받은 자료가 깨져 있음")
    except (SourceError, OSError, EOFError) as error:
        log.warning("모아 둔 자료로 시작하지 못함: %s", error)
        draft.unlink(missing_ok=True)
        return False
    draft.replace(path)
    log.info("모아 둔 자료로 시작함(%.1fMB)", path.stat().st_size / 1e6)
    return True


def _is_sound(path: Path) -> bool:
    try:
        with closing(sqlite3.connect(path)) as raw:
            checked = raw.execute("PRAGMA quick_check").fetchone()[0]
            return checked == "ok" and raw.execute("SELECT count(*) FROM fetch_log").fetchone()[0] > 0
    except sqlite3.DatabaseError:
        return False
