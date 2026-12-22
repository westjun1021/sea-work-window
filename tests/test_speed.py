"""자료가 90일 치 쌓였을 때 화면마다 일을 얼마나 하는지. 컴퓨터마다 다른 시간 대신 SQLite가 밟은 명령의 수를 센다."""

from dataclasses import replace

import pytest
from conftest import NOW
from fastapi.testclient import TestClient
from sqlalchemy import event

from seawindow import db
from seawindow.collect import run_all
from seawindow.web.app import create_app

STEP = 10_000
ENOUGH = 20_000_000  # 무료 서버의 CPU로 몇 초


@pytest.fixture
def full(tmp_path, client, with_key):
    engine = db.connect(f"sqlite:///{(tmp_path / 'full.db').as_posix()}")
    run_all(engine, client, replace(with_key, backfill_days=90), NOW)
    yield engine
    engine.dispose()


@pytest.mark.parametrize("path", ["/", "/score", "/score?lead=3&days=30", "/score?station=RKPK", "/status", "/metrics"])
def test_자료가_쌓여도_화면이_느려지지_않는다(full, settings, path):
    steps = 0

    def count():
        nonlocal steps
        steps += STEP
        return steps > ENOUGH  # 넘으면 질의를 멈춘다

    @event.listens_for(full, "checkout")
    def watch(raw, _record, _proxy):
        raw.set_progress_handler(count, STEP)

    web = TestClient(create_app(full, settings, clock=lambda: NOW))
    assert web.get(path).status_code == 200
    assert steps <= ENOUGH
