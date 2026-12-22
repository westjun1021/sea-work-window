"""국립해양조사원 조위관측소가 잰 바람. 바다 바로 곁에서 재서 공항보다 앞바다 바람에 가깝다."""

from __future__ import annotations

from collections import defaultdict
from datetime import UTC, date, datetime, timedelta

import httpx

from ..catalog import Station
from ..config import KST
from .airport import Observed
from .data_go_kr import fetch_items
from .http import SourceError

URL = "https://apis.data.go.kr/1192136/surveyWind/GetSurveyWindApiService"
EVERY = 10  # 분
NEAR = timedelta(minutes=EVERY)


def fetch_day(client: httpx.Client, key: str, station: Station, day: date) -> list[Observed]:
    """하루 치(한국 날짜)를 정시마다 하나로 묶는다. 1분 값은 들쭉날쭉해서 정시 앞뒤 10분까지 평균한다."""
    items = fetch_items(
        client, URL, key, {"type": "json", "obsCode": station.id, "reqDate": f"{day:%Y%m%d}", "min": EVERY}
    )
    by_hour: dict[datetime, list[float]] = defaultdict(list)
    for item in items:
        if item.get("obsvtrNm") != station.name:
            raise SourceError(f"{station.name}이 아닌 {item.get('obsvtrNm')} 관측이 옴")
        speed = _number(item.get("wspd"))
        if speed is None:
            continue
        at = datetime.fromisoformat(item["obsrvnDt"]).replace(tzinfo=KST).astimezone(UTC)
        hour = (at + timedelta(minutes=30)).replace(minute=0, second=0, microsecond=0)
        if abs(at - hour) <= NEAR:
            by_hour[hour].append(speed)
    return [
        Observed(hour, round(sum(speeds) / len(speeds), 2), None)
        for hour, speeds in sorted(by_hour.items())
        if len(speeds) >= 2
    ]


def _number(value) -> float | None:
    """잰 값이 없으면 빈칸이나 '-'가 온다."""
    try:
        speed = float(value)
    except (TypeError, ValueError):
        return None
    return speed if 0 <= speed < 90 else None
