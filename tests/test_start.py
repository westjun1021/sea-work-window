import socket

import httpx
import pytest

from seawindow import __main__ as start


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
