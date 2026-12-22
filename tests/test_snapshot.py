import gzip
from dataclasses import replace
from datetime import timedelta

import httpx
import pytest
from conftest import HOUR, NOW
from sqlalchemy import func, select

from seawindow import __main__ as start
from seawindow import db, snapshot
from seawindow.collect import run_all
from seawindow.config import load_settings
from seawindow.db import forecast_run, observation
from seawindow.sources.http import new_client

URL = "https://example.com/seawindow.db.gz"


@pytest.fixture
def lite(tmp_path, client, settings):
    """자료를 한 번 모은 SQLite. 내보내기는 SQLite에서만 쓰므로 PostgreSQL로 시험할 때도 이것을 쓴다."""
    engine = db.connect(f"sqlite:///{(tmp_path / 'full.db').as_posix()}")
    run_all(engine, client, settings, NOW)
    yield engine
    engine.dispose()


@pytest.fixture
def empty(tmp_path, settings):
    """빈 서버의 설정."""
    return replace(settings, database_url=f"sqlite:///{(tmp_path / 'new' / 'seawindow.db').as_posix()}", seed_url=URL)


def answering(content: bytes, status: int = 200) -> httpx.Client:
    return new_client(httpx.MockTransport(lambda request: httpx.Response(status, content=content)))


def rows(engine, table) -> int:
    with engine.connect() as conn:
        return conn.execute(select(func.count()).select_from(table)).scalar()


def test_내보낸_자료로_빈_서버를_시작한다(lite, empty, tmp_path):
    size = snapshot.save(lite, tmp_path / "out.gz")
    assert size == (tmp_path / "out.gz").stat().st_size
    assert not list(tmp_path.glob("*.tmp"))
    with answering((tmp_path / "out.gz").read_bytes()) as client:
        assert snapshot.restore(client, empty) is True
        fresh = db.connect(empty.database_url)
        assert rows(fresh, observation) == rows(lite, observation) > 100
        fresh.dispose()
        assert snapshot.restore(client, empty) is False  # 이미 자료가 있으면 덮어쓰지 않는다


@pytest.mark.parametrize("content", [b"not gzip", gzip.compress(b"not a database"), gzip.compress(b"")])
def test_깨진_자료는_쓰지_않는다(empty, content):
    with answering(content) as client:
        assert snapshot.restore(client, empty) is False
    assert not list((empty.data_dir / "new").iterdir())


def test_아직_올라온_자료가_없어도_켜진다(empty):
    with answering(b"", 404) as client:
        assert snapshot.restore(client, empty) is False


def test_배포_서비스가_정한_포트를_쓴다():
    assert load_settings({"PORT": "10000"}).port == 10000
    assert load_settings({"PORT": "10000", "SEAWINDOW_PORT": "9000"}).port == 9000


def test_오래된_예보_회차를_지운다(engine, client, weather, settings):
    short = replace(settings, keep_days=1)
    run_all(engine, client, short, NOW)
    before = rows(engine, forecast_run)
    weather.now, weather.wind = NOW + timedelta(days=2), lambda model, t: 6.0
    run_all(engine, client, short, weather.now)
    assert rows(engine, forecast_run) == before  # 새 회차가 들어온 만큼 옛 회차가 나갔다


def test_새로_끊긴_회차에만_실패로_알린다(engine, client, weather, settings, capsys):
    run_all(engine, client, settings, NOW)
    assert start._print_health(engine, settings) == 0
    weather.broken["marine-api"] = 500
    codes = []
    for hours in (1, 4, 5):
        run_all(engine, client, settings, NOW + HOUR * hours)
        codes.append(start._print_health(engine, settings))
    assert codes == [0, 1, 0]
    assert "새로 끊김: 파고 예보가 끊겼어요" in capsys.readouterr().out
