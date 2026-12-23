import socket
from dataclasses import replace
from datetime import UTC, datetime

import httpx
import pytest

from seawindow import __main__ as start
from seawindow.sources.http import new_client


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        (httpx.Response(200, json={"ok": True, "app": "sea-work-window"}), True),
        (httpx.Response(200, json={"ok": True}), False),  # 다른 프로그램
        (httpx.Response(200, json=["app"]), False),
        (httpx.Response(200, text="<html>"), False),
    ],
)
def test_같은_프로그램이_켜져_있는지_알아본다(monkeypatch, answer, expected):
    monkeypatch.setattr(httpx, "get", lambda url, timeout: answer)
    assert start._already_running("http://127.0.0.1:8420") is expected


def test_아무것도_없으면_꺼져_있는_것이다():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    assert start._already_running(f"http://127.0.0.1:{port}") is False


def test_쓰는_포트는_건너뛴다():
    with socket.socket() as busy:
        busy.bind(("127.0.0.1", 0))
        busy.listen()
        wanted = busy.getsockname()[1]
        assert start._free_port("127.0.0.1", wanted) > wanted


def test_일부만_못_받으면_종료_코드로_구분한다(monkeypatch, tmp_path, weather, settings):
    """GitHub에서 모으는 작업은 일부가 실패해도 받은 것은 올리고, 프로그램이 멈췄을 때만 올리지 않는다."""
    mine = replace(settings, database_url=f"sqlite:///{(tmp_path / 'main.db').as_posix()}")
    monkeypatch.setattr(start, "load_settings", lambda: mine)
    monkeypatch.setattr(start, "new_client", lambda: new_client(httpx.MockTransport(weather)))
    monkeypatch.setattr("seawindow.sources.http.time.sleep", lambda seconds: None)
    weather.now = datetime.now(UTC)
    assert start.main(["collect"]) == 0
    weather.broken["marine-api"] = 500
    assert start.main(["collect"]) == start.SOME_FAILED != 1
    assert start.main(["snapshot", "--out", str(tmp_path / "out.gz")]) == 0
    assert (tmp_path / "out.gz").stat().st_size > 1000
