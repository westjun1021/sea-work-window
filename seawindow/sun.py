"""해 뜨고 지는 시각. NOAA의 간이 계산식이라 오차가 1~2분 안이다."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from math import acos, cos, degrees, pi, radians, sin, tan


def daylight(day: date, lat: float, lon: float) -> tuple[datetime, datetime]:
    """그 날(현지 날짜)의 일출과 일몰을 UTC로 돌려준다."""
    g = 2 * pi / 365 * (day.timetuple().tm_yday - 1)
    equation = 229.18 * (
        0.000075 + 0.001868 * cos(g) - 0.032077 * sin(g) - 0.014615 * cos(2 * g) - 0.040849 * sin(2 * g)
    )
    tilt = (
        0.006918
        - 0.399912 * cos(g)
        + 0.070257 * sin(g)
        - 0.006758 * cos(2 * g)
        + 0.000907 * sin(2 * g)
        - 0.002697 * cos(3 * g)
        + 0.00148 * sin(3 * g)
    )
    angle = degrees(acos(cos(radians(90.833)) / (cos(radians(lat)) * cos(tilt)) - tan(radians(lat)) * tan(tilt)))
    midnight = datetime(day.year, day.month, day.day, tzinfo=UTC)
    sunrise = midnight + timedelta(minutes=720 - 4 * (lon + angle) - equation)
    sunset = midnight + timedelta(minutes=720 - 4 * (lon - angle) - equation)
    return sunrise, sunset
