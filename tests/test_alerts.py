from datetime import timedelta

import pytest
from conftest import HOUR, NOW
from sqlalchemy import select

from seawindow.collect import run_all
from seawindow.db import alert

FIRST = NOW.replace(minute=0)


@pytest.fixture
def step(engine, client, weather, settings):
    """몇 시간 뒤에 수집을 한 번 돌리고, 그때까지 쌓인 계획 알림 제목을 돌려준다."""

    def run(hours: float) -> list[str]:
        weather.now = NOW + timedelta(hours=hours)
        run_all(engine, client, settings, weather.now)
        with engine.connect() as conn:
            return list(
                conn.execute(select(alert.c.title).where(alert.c.kind == "plan").order_by(alert.c.id)).scalars()
            )

    return run


def blow(weather, *spans: tuple[int, int]) -> None:
    """지금부터 몇 시간 뒤에 바람이 센지 정한다. 바지선 기준은 15m/s."""

    def wind(model, t):
        offset = (t - FIRST) / HOUR
        return 20.0 if any(a < offset <= b for a, b in spans) else 5.0

    weather.wind = wind


def test_처음에는_알리지_않는다(step):
    assert step(0) == []


def test_시간이_흐르기만_하면_알리지_않는다(step, weather):
    blow(weather, (30, 40))
    for hour in range(8):
        assert step(hour) == []


def test_크게_줄면_알린다(step, weather):
    step(0)
    blow(weather, (10, 15))
    titles = step(1)
    assert len(titles) == 1
    assert titles[0].startswith("부산 북항 바지선 공사: 작업 가능 시간이")
    assert "줄었어요" in titles[0]
    assert step(2) == titles  # 같은 내용을 되풀이하지 않는다


def test_한_시간_바뀐_것은_알리지_않지만_쌓이면_알린다(step, weather):
    blow(weather, (20, 24))
    step(0)
    blow(weather, (20, 25))
    assert step(1) == []
    blow(weather, (20, 26))  # 직전과는 1시간 차이지만 알려 준 계획과는 2시간 차이
    assert len(step(2)) == 1


def test_늘어나도_알린다(step, weather):
    blow(weather, (10, 20))
    step(0)
    blow(weather)
    assert "늘었어요" in step(1)[0]


def test_예보를_못_받으면_나빠졌다고_알리지_않는다(step, weather):
    step(0)
    weather.broken = {"api": 500, "marine-api": 500}
    assert step(20) == []  # 12시간이 넘은 예보는 쓰지 않으므로 모두 '모름'이 된다


def test_먼_예보의_변화는_알리지_않는다(step, weather):
    step(0)
    blow(weather, (55, 65))
    assert step(1) == []
