"""설정. 환경 변수나 프로젝트 폴더의 .env에서 읽고, 아무것도 없으면 기본값으로 바로 돌아간다."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from datetime import timedelta, timezone
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parent.parent
KEY_NAME = "DATA_GO_KR_KEY"

# 한국은 서머타임이 없어 고정값이면 충분하다. 윈도에는 시간대 데이터가 없어서 zoneinfo를 쓰면 패키지가 더 필요하다
KST = timezone(timedelta(hours=9), "KST")


@dataclass(frozen=True)
class Settings:
    database_url: str
    data_dir: Path
    host: str = "127.0.0.1"
    port: int = 8420
    collect_minutes: int = 60  # 몇 분마다 수집할지
    stale_hours: int = 3  # 이 시간 동안 한 번도 못 받으면 '끊김'으로 본다
    backfill_days: int = 90  # 처음 켰을 때 채워 넣을 지난 예보·관측 기간
    keep_days: int = 30  # 바뀌기 전의 예보를 며칠 보관할지
    read_only: bool = False  # 공개 서버에서는 기준을 바꾸지 못하게 한다
    webhook_url: str | None = None  # 디스코드 웹훅 주소(선택)
    seed_url: str | None = None  # 자료가 없을 때 내려받아 시작할 파일(선택)
    env_file: Path = ROOT / ".env"

    def data_key(self) -> str | None:
        """공공데이터포털 인증키. 화면에서 넣으면 다시 켜지 않아도 쓰이도록 부를 때마다 읽는다."""
        return clean_key(os.environ.get(KEY_NAME) or _read_env_file(self.env_file).get(KEY_NAME) or "")


def _read_env_file(path: Path) -> dict[str, str]:
    if not path.is_file():
        return {}
    pairs = {}
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            pairs[key.strip()] = value.strip().strip("\"'")
    return pairs


def clean_key(text: str) -> str | None:
    """붙여 넣은 인증키를 다듬는다. 포털은 같은 키를 두 모양(인코딩, 디코딩)으로 주는데 어느 쪽이든 받는다."""
    key = unquote("".join(text.split()))
    return key if re.fullmatch(r"[A-Za-z0-9+/=_-]{20,200}", key) else None


def save_key(path: Path, key: str) -> None:
    """.env에서 인증키 줄만 바꾸고 나머지는 그대로 둔다."""
    lines = path.read_text(encoding="utf-8-sig").splitlines() if path.is_file() else []
    lines = [line for line in lines if not line.strip().startswith(f"{KEY_NAME}=")]
    draft = path.with_name(path.name + ".tmp")
    draft.write_text("\n".join([*lines, f"{KEY_NAME}={key}", ""]), encoding="utf-8")
    draft.replace(path)  # 쓰다가 꺼져도 원래 파일이 깨지지 않는다


def load_settings(env: dict[str, str] | None = None) -> Settings:
    """실제 환경 변수가 .env보다 앞선다."""
    env = {**_read_env_file(ROOT / ".env"), **os.environ} if env is None else env
    data_dir = Path(env.get("SEAWINDOW_DATA_DIR") or ROOT / "data")
    return Settings(
        database_url=env.get("DATABASE_URL") or f"sqlite:///{(data_dir / 'seawindow.db').as_posix()}",
        data_dir=data_dir,
        host=env.get("SEAWINDOW_HOST") or "127.0.0.1",
        port=int(env.get("SEAWINDOW_PORT") or env.get("PORT") or 8420),  # PORT는 배포 서비스가 정해 준다
        collect_minutes=max(10, int(env.get("SEAWINDOW_COLLECT_MINUTES") or 60)),
        stale_hours=int(env.get("SEAWINDOW_STALE_HOURS") or 3),
        backfill_days=int(env.get("SEAWINDOW_BACKFILL_DAYS") or 90),
        keep_days=int(env.get("SEAWINDOW_KEEP_DAYS") or 30),
        read_only=(env.get("SEAWINDOW_READ_ONLY") or "").lower() in {"1", "true", "yes"},
        webhook_url=env.get("SEAWINDOW_WEBHOOK_URL") or None,
        seed_url=env.get("SEAWINDOW_SEED_URL") or None,
    )
