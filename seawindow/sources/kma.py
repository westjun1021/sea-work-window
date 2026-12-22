"""기상청 단기예보. 5km 격자마다 한 시간 간격의 바람과 파고를 하루 여덟 번 발표한다. 돌풍은 없다."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import httpx

from ..config import KST
from .data_go_kr import fetch_items
from .http import SourceError
from .open_meteo import Point

URL = "https://apis.data.go.kr/1360000/VilageFcstInfoService_2.0/getVilageFcst"
PAGE_SIZE = 1000
ISSUED_AT = (2, 5, 8, 11, 14, 17, 20, 23)  # 발표 시각(한국 시각)
READY_AFTER = timedelta(minutes=12)  # 발표하고 10분쯤 뒤부터 받을 수 있다
MISSING = 900  # 이보다 크거나 음수로 작으면 '값 없음'이라는 뜻이다


@dataclass(frozen=True)
class Issue:
    """발표 한 번."""

    issued_at: datetime
    points: tuple[Point, ...]


def fetch_issue(client: httpx.Client, key: str, grid: tuple[int, int], now: datetime) -> Issue:
    """가장 최근 발표를 받는다. 아직 올라오지 않았으면 그 앞의 발표를 받는다."""
    newest = last_issue(now)
    for issued_at in (newest, last_issue(newest - timedelta(minutes=1) + READY_AFTER)):
        items = fetch_items(
            client,
            URL,
            key,
            {
                "dataType": "JSON",
                "base_date": f"{issued_at:%Y%m%d}",
                "base_time": f"{issued_at:%H%M}",
                "nx": grid[0],
                "ny": grid[1],
            },
            PAGE_SIZE,
        )
        if items:
            return Issue(issued_at.astimezone(UTC), _points(items))
    raise SourceError("기상청 단기예보가 비어 있음")


def last_issue(now: datetime) -> datetime:
    """지금 받을 수 있는 가장 최근 발표 시각(한국 시각)."""
    local = (now - READY_AFTER).astimezone(KST)
    earlier = [h for h in ISSUED_AT if h <= local.hour]
    day = local if earlier else local - timedelta(days=1)
    return day.replace(hour=earlier[-1] if earlier else ISSUED_AT[-1], minute=0, second=0, microsecond=0)


def _points(items: list[dict]) -> tuple[Point, ...]:
    found: dict[datetime, dict[str, float]] = {}
    for item in items:
        name = {"WSD": "wind", "WAV": "wave"}.get(item["category"])
        if name is None:
            continue
        value = float(item["fcstValue"])
        # 육지 격자는 파고를 0으로 준다. 잔잔한 것이 아니라 바다가 아닌 것이다
        if abs(value) >= MISSING or (name == "wave" and value <= 0):
            continue
        at = datetime.strptime(item["fcstDate"] + item["fcstTime"], "%Y%m%d%H%M").replace(tzinfo=KST)
        found.setdefault(at.astimezone(UTC), {})[name] = value
    if not any("wind" in values for values in found.values()):
        raise SourceError("기상청 응답에 풍속이 없음")
    return tuple(Point(at, **found[at]) for at in sorted(found))


def to_grid(lat: float, lon: float) -> tuple[int, int]:
    """위도와 경도를 단기예보 격자 번호로 바꾼다(기상청 활용가이드의 람베르트 정각원추도법)."""
    radius = 6371.00877 / 5.0
    first, second, lon0, lat0 = (math.radians(v) for v in (30.0, 60.0, 126.0, 38.0))
    slope = lambda angle: math.tan(math.pi / 4 + angle / 2)  # noqa: E731
    n = math.log(math.cos(first) / math.cos(second)) / math.log(slope(second) / slope(first))
    scale = radius * slope(first) ** n * math.cos(first) / n
    here, origin = scale / slope(math.radians(lat)) ** n, scale / slope(lat0) ** n
    turn = n * (math.radians(lon) - lon0)
    return int(here * math.sin(turn) + 43.5), int(origin - here * math.cos(turn) + 136.5)
