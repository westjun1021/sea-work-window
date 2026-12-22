"""공공데이터포털(data.go.kr). 인증키 하나로 기상청 단기예보와 국립해양조사원 관측을 받는다.

- 기상청 단기예보:       https://www.data.go.kr/data/15084084/openapi.do
- 조위관측소 풍향, 풍속: https://www.data.go.kr/data/15142518/openapi.do
"""

from __future__ import annotations

import re

import httpx

from .http import SourceError, fetch

PAGE_SIZE = 300  # 국립해양조사원이 한 번에 주는 최댓값
NO_DATA = {"3", "03"}
NOT_ALLOWED = "인증키가 등록되지 않았거나 활용신청이 아직 승인되지 않음"
REASONS = {
    "20": NOT_ALLOWED,
    "22": "하루에 부를 수 있는 횟수를 넘김",
    "30": NOT_ALLOWED,
    "31": "인증키 사용 기간이 끝남",
}


def fetch_items(client: httpx.Client, url: str, key: str, params: dict, page_size: int = PAGE_SIZE) -> list[dict]:
    """여러 쪽에 나뉜 결과를 모두 받는다. 자료가 없는 날은 빈 목록이다."""
    found: list[dict] = []
    page = 1
    while True:
        body = _fetch_page(client, url, {**params, "serviceKey": key, "pageNo": page, "numOfRows": page_size})
        items = _items(body)
        found += items
        if not items or len(found) >= int(body.get("totalCount") or 0):
            return found
        page += 1


def _fetch_page(client: httpx.Client, url: str, params: dict) -> dict:
    host = httpx.URL(url).host
    try:
        response = fetch(client, url, params)
    except SourceError as error:
        if error.status in {401, 403}:
            raise SourceError(NOT_ALLOWED, error.status) from None
        if error.status == 429:
            raise SourceError(REASONS["22"], 429) from None
        raise
    try:
        payload = response.json()
        payload = payload.get("response", payload)
        code = str(payload["header"]["resultCode"])
    except (ValueError, KeyError, TypeError, AttributeError):
        # 인증키가 틀리면 JSON을 달라고 해도 XML로 답한다
        refused = re.search(r"<returnReasonCode>\s*(\d+)", response.text)
        code = refused.group(1).zfill(2) if refused else ""
        raise SourceError(REASONS.get(code) or f"{host} 응답 모양이 다름 {code}".strip()) from None
    if code in NO_DATA:
        return {}
    if code.strip("0"):
        raise SourceError(REASONS.get(code) or f"{host} 오류 {code} {payload['header'].get('resultMsg', '')}".strip())
    return payload.get("body") or {}


def _items(body: dict) -> list[dict]:
    items = body.get("items") or {}
    found = items.get("item", []) if isinstance(items, dict) else items
    return [found] if isinstance(found, dict) else list(found)
