"""공항 정시 관측(METAR). 예보를 채점할 때 정답으로 쓴다.

- 최근 며칠: 미국 항공기상센터(NOAA AWC)  https://aviationweather.gov/data/api/
- 그 이전:   아이오와 주립대 기록 보관소(IEM) https://mesonet.agron.iastate.edu/request/download.phtml
"""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

import httpx

from ..catalog import Station
from .http import SourceError, fetch, fetch_json

RECENT_URL = "https://aviationweather.gov/api/data/metar"
HISTORY_URL = "https://mesonet.agron.iastate.edu/cgi-bin/request/asos.py"

KNOT = 0.514444  # 1노트 = 0.514444 m/s


@dataclass(frozen=True)
class Observed:
    observed_at: datetime
    wind: float
    gust: float | None


def fetch_recent(client: httpx.Client, station: Station, hours: int = 30) -> list[Observed]:
    payload = fetch_json(client, RECENT_URL, {"ids": station.id, "format": "json", "hours": hours})
    if not isinstance(payload, list):
        raise SourceError("공항 관측 응답이 목록이 아님")
    found = []
    for report in payload:
        speed, when = report.get("wspd"), report.get("obsTime")
        if speed is None or when is None:  # 풍속계가 고장 난 시각은 건너뛴다. 0으로 보면 '잔잔함'이 된다
            continue
        gust = report.get("wgst")
        found.append(
            Observed(
                datetime.fromtimestamp(int(when), UTC),
                round(float(speed) * KNOT, 2),
                round(float(gust) * KNOT, 2) if gust is not None else None,
            )
        )
    if not found:
        raise SourceError(f"{station.name} 관측이 비어 있음")
    return found


def fetch_history(client: httpx.Client, station: Station, start: date, end: date) -> list[Observed]:
    """start부터 end까지(end 포함) 정시 관측을 받는다."""
    stop = end + timedelta(days=1)
    text = fetch(
        client,
        HISTORY_URL,
        [
            ("station", station.id),
            ("data", "sknt"),
            ("data", "gust"),
            ("year1", start.year),
            ("month1", start.month),
            ("day1", start.day),
            ("year2", stop.year),
            ("month2", stop.month),
            ("day2", stop.day),
            ("tz", "Etc/UTC"),
            ("format", "onlycomma"),
            ("latlon", "no"),
            ("missing", "empty"),
            ("direct", "no"),
            ("report_type", "3"),  # 정시 관측만
        ],
    ).text
    rows = csv.DictReader(io.StringIO(text))
    if not rows.fieldnames or "sknt" not in rows.fieldnames:
        raise SourceError(f"관측 기록 응답 모양이 다름: {text[:80]!r}")
    return [
        Observed(
            datetime.strptime(row["valid"], "%Y-%m-%d %H:%M").replace(tzinfo=UTC),
            round(float(row["sknt"]) * KNOT, 2),
            round(float(row["gust"]) * KNOT, 2) if row.get("gust") else None,
        )
        for row in rows
        if row["sknt"]
    ]
