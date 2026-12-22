"""Open-Meteo: 여러 나라 기상청의 예보를 한 형식으로 준다. 인증키가 필요 없고 비상업 용도는 무료다(CC BY 4.0).

- 예보:      https://open-meteo.com/en/docs
- 파고:      https://open-meteo.com/en/docs/marine-weather-api
- 지난 예보: https://open-meteo.com/en/docs/previous-runs-api
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime

import httpx

from ..catalog import LEAD_DAYS, WAVE_MODELS, WIND_MODELS, Spot, Station
from .http import SourceError, fetch_json

FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
MARINE_URL = "https://marine-api.open-meteo.com/v1/marine"
PREVIOUS_URL = "https://previous-runs-api.open-meteo.com/v1/forecast"

FORECAST_DAYS = 5  # 오늘을 포함해 5일. 72시간 뒤까지 넉넉히 덮는다


@dataclass(frozen=True)
class Point:
    valid_at: datetime
    wind: float | None = None
    gust: float | None = None
    wave: float | None = None


@dataclass(frozen=True)
class Series:
    spot: str
    kind: str  # wind | wave
    model: str
    points: tuple[Point, ...]


@dataclass(frozen=True)
class LeadValue:
    model: str
    lead_day: int
    valid_at: datetime
    wind: float


def fetch_wind(client: httpx.Client, spots: Sequence[Spot]) -> list[Series]:
    payload = fetch_json(
        client,
        FORECAST_URL,
        {
            **_where(spots),
            "hourly": "wind_speed_10m,wind_gusts_10m",
            "models": ",".join(WIND_MODELS),
            "wind_speed_unit": "ms",
            "timezone": "GMT",
            "forecast_days": FORECAST_DAYS,
        },
    )
    found = []
    for place, block in zip(spots, _blocks(payload, len(spots)), strict=True):
        times = _times(block)
        for model in WIND_MODELS:
            winds = _column(block, "wind_speed_10m", model, "m/s")
            gusts = _column(block, "wind_gusts_10m", model, "m/s")
            points = tuple(
                Point(t, wind=w, gust=g) for t, w, g in zip(times, winds, gusts, strict=True) if w is not None
            )
            if points:  # 모델 하나가 통째로 비어 올 때가 있다. 0으로 채우지 않고 뺀다
                found.append(Series(place.id, "wind", model, points))
    return found


def fetch_wave(client: httpx.Client, spots: Sequence[Spot]) -> list[Series]:
    payload = fetch_json(
        client,
        MARINE_URL,
        {
            **_where(spots),
            "hourly": "wave_height",
            "models": ",".join(WAVE_MODELS),
            "timezone": "GMT",
            "forecast_days": FORECAST_DAYS,
        },
    )
    found = []
    for place, block in zip(spots, _blocks(payload, len(spots)), strict=True):
        times = _times(block)
        for model in WAVE_MODELS:
            waves = _column(block, "wave_height", model, "m")
            points = tuple(Point(t, wave=h) for t, h in zip(times, waves, strict=True) if h is not None)
            if points:
                found.append(Series(place.id, "wave", model, points))
    return found


def fetch_lead(client: httpx.Client, station: Station, start: date, end: date) -> list[LeadValue]:
    """관측소 지점의 하루 전·이틀 전·사흘 전 예보를 날짜 범위로 받는다."""
    names = [f"wind_speed_10m_previous_day{lead}" for lead in LEAD_DAYS]
    payload = fetch_json(
        client,
        PREVIOUS_URL,
        {
            "latitude": station.lat,
            "longitude": station.lon,
            "hourly": ",".join(names),
            "models": ",".join(WIND_MODELS),
            "wind_speed_unit": "ms",
            "timezone": "GMT",
            "start_date": start.isoformat(),
            "end_date": end.isoformat(),
        },
    )
    [block] = _blocks(payload, 1)
    times = _times(block)
    return [
        LeadValue(model, lead, t, value)
        for model in WIND_MODELS
        for lead, name in zip(LEAD_DAYS, names, strict=True)
        for t, value in zip(times, _column(block, name, model, "m/s"), strict=True)
        if value is not None
    ]


def _where(spots: Sequence[Spot]) -> dict[str, str]:
    return {
        "latitude": ",".join(str(s.lat) for s in spots),
        "longitude": ",".join(str(s.lon) for s in spots),
    }


# --- 응답이 약속한 모양인지 확인한다. 조용히 틀린 값을 쓰는 것보다 멈추는 편이 낫다 ---


def _blocks(payload, expected: int) -> list[dict]:
    blocks = payload if isinstance(payload, list) else [payload]
    if len(blocks) != expected or not all(isinstance(b, dict) and "hourly" in b for b in blocks):
        reason = payload.get("reason", "") if isinstance(payload, dict) else ""
        raise SourceError(f"Open-Meteo 응답 모양이 다름 {reason}".strip())
    return blocks


def _times(block: dict) -> list[datetime]:
    try:
        return [datetime.fromisoformat(t).replace(tzinfo=UTC) for t in block["hourly"]["time"]]
    except (KeyError, TypeError, ValueError) as error:
        raise SourceError("Open-Meteo 응답에 시각이 없음") from error


def _column(block: dict, name: str, model: str, unit: str) -> list[float | None]:
    key = f"{name}_{model}"
    values = block["hourly"].get(key)
    if values is None or len(values) != len(block["hourly"]["time"]):
        raise SourceError(f"Open-Meteo 응답에 {key}가 없거나 길이가 다름")
    if all(v is None for v in values):
        return values
    got = block.get("hourly_units", {}).get(key)
    if got != unit:
        raise SourceError(f"{key} 단위가 {unit}이 아니라 {got}")
    return values
