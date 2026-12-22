"""요청 한 번을 끈질기게 보낸다. 잠깐의 장애는 다시 시도하고, 고칠 수 없는 오류는 바로 알린다."""

from __future__ import annotations

import random
import time

import httpx

from .. import APP, __version__

TRY_AGAIN = {408, 425, 429, 500, 502, 503, 504}
ATTEMPTS = 3


class SourceError(RuntimeError):
    """바깥 데이터를 받지 못했거나, 약속한 모양과 다를 때."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


def new_client(transport: httpx.BaseTransport | None = None) -> httpx.Client:
    return httpx.Client(
        timeout=httpx.Timeout(30, connect=10),
        headers={"User-Agent": f"{APP}/{__version__}"},
        follow_redirects=True,
        transport=transport,
    )


def fetch(client: httpx.Client, url: str, params: dict | list) -> httpx.Response:
    host = httpx.URL(url).host
    problem, status = "", None
    for attempt in range(ATTEMPTS):
        if attempt:
            # 1초, 3초. 여러 대가 한꺼번에 다시 두드리지 않게 조금씩 어긋나게 쉰다
            time.sleep(3 ** (attempt - 1) + random.random())
        try:
            response = client.get(url, params=params)
        except httpx.HTTPError as error:
            problem, status = f"{host} 연결 실패({type(error).__name__})", None
            continue
        if response.status_code in TRY_AGAIN:
            problem, status = f"{host} 응답 {response.status_code}", response.status_code
            continue
        if response.status_code >= 400:
            raise SourceError(f"{host} 응답 {response.status_code}: {response.text[:120]}", response.status_code)
        return response
    raise SourceError(f"{problem}, {ATTEMPTS}번 시도함", status)


def fetch_json(client: httpx.Client, url: str, params: dict | list):
    response = fetch(client, url, params)
    try:
        return response.json()
    except ValueError as error:
        raise SourceError(f"{httpx.URL(url).host}가 JSON이 아닌 응답을 보냄") from error
