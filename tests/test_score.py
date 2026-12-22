import random
from datetime import timedelta

import pytest
from conftest import HOUR, NOW

from seawindow.catalog import AIRPORT, KMA, WIND_MODELS
from seawindow.db import lead_forecast, observation, upsert
from seawindow.score import build_report

TOP = NOW.replace(minute=0)


def store(engine, rows: list[tuple[float, dict[str, float]]], lead_day: int = 1) -> None:
    """rows: (실제 바람, {모델: 예보})를 최근 시각부터 거꾸로 넣는다."""
    with engine.begin() as conn:
        times = [TOP - HOUR * i for i in range(len(rows))]
        upsert(
            conn,
            observation,
            [
                {"station": AIRPORT.id, "observed_at": t, "wind": actual, "gust": None}
                for t, (actual, _) in zip(times, rows, strict=True)
            ],
        )
        upsert(
            conn,
            lead_forecast,
            [
                {"station": AIRPORT.id, "model": m, "lead_day": lead_day, "valid_at": t, "wind": w}
                for t, (_, forecasts) in zip(times, rows, strict=True)
                for m, w in forecasts.items()
            ],
        )


def report(engine, limit: float = 10, lead_day: int = 1, days: int = 90):
    with engine.connect() as conn:
        return build_report(conn, AIRPORT, lead_day, limit, NOW, days)


def same(value: float) -> dict[str, float]:
    return dict.fromkeys(WIND_MODELS, value)


def test_적중률이_높아도_센_바람을_모두_놓칠_수_있다(engine):
    store(engine, [(12, same(9))] + [(3, same(3))] * 99)
    result = report(engine)
    for score in result.scores:
        assert score.accuracy == pytest.approx(0.99)
        assert (score.caught, score.missed) == (0, 1)


def test_하나라도_넘으면_멈추는_규칙이_더_많이_잡고_더_자주_멈춘다(engine):
    one_warns = same(5) | {"jma_msm": 11}
    store(engine, [(12, one_warns), (12, same(12)), (4, one_warns), (4, same(4))])
    any_rule, half_rule = report(engine).pick("rule")
    assert (any_rule.caught, any_rule.false_stop) == (2, 1)
    assert (half_rule.caught, half_rule.false_stop) == (1, 0)


def test_평균_오차와_치우침(engine):
    store(engine, [(5, same(7)), (5, same(4))])
    model = report(engine).pick("model")[0]
    assert model.mean_error == pytest.approx(1.5)
    assert model.bias == pytest.approx(0.5)


def test_모델이_다_모이지_않은_시각은_채점에서_뺀다(engine):
    missing = {m: 5.0 for m in list(WIND_MODELS)[1:]}
    store(engine, [(12, missing)] + [(4, same(4))] * 19)
    result = report(engine)
    assert (result.hours, result.windy) == (19, 0)


def test_이제_막_모으기_시작한_예보는_기다렸다가_함께_채점한다(engine):
    """기상청은 받기 시작한 날부터 쌓인다. 거기에 맞추면 90일 비교가 몇 시간짜리가 된다."""
    store(engine, [(4, same(4) | {KMA: 5})] * 30 + [(4, same(4))] * 70)
    result = report(engine)
    assert result.hours == 100
    assert result.waiting == {"한국 기상청": 30}
    assert "한국 기상청" not in [s.name for s in result.scores]

    short = report(engine, days=1)  # 기간을 좁히면 다 모여 있다
    assert short.waiting == {}
    assert "한국 기상청" in [s.name for s in short.scores]


def test_다른_날_전_예보와_섞이지_않는다(engine):
    store(engine, [(4, same(4))], lead_day=2)
    assert report(engine, lead_day=1).scores == []
    assert report(engine, lead_day=2).hours == 1


def test_90일이_지난_것은_보지_않는다(engine):
    with engine.begin() as conn:
        old = TOP - timedelta(days=91)
        upsert(conn, observation, [{"station": AIRPORT.id, "observed_at": old, "wind": 12.0, "gust": None}])
        upsert(
            conn,
            lead_forecast,
            [{"station": AIRPORT.id, "model": m, "lead_day": 1, "valid_at": old, "wind": 1.0} for m in WIND_MODELS],
        )
    assert report(engine).hours == 0


def test_SQL로_센_값이_파이썬으로_센_값과_같다(engine):
    rng = random.Random(7)
    rows = [(rng.uniform(0, 15), {m: rng.uniform(0, 15) for m in WIND_MODELS}) for _ in range(300)]
    store(engine, rows)
    limit = 8.0
    result = report(engine, limit)
    windy = [r for r in rows if r[0] >= limit]
    calm = [r for r in rows if r[0] < limit]
    over = lambda r: sum(v >= limit for v in r[1].values())  # noqa: E731
    any_rule, half_rule = result.pick("rule")
    assert (any_rule.windy, any_rule.caught, any_rule.false_stop) == (
        len(windy),
        sum(over(r) >= 1 for r in windy),
        sum(over(r) >= 1 for r in calm),
    )
    assert (half_rule.caught, half_rule.false_stop) == (
        sum(over(r) >= 3 for r in windy),
        sum(over(r) >= 3 for r in calm),
    )
    names = {v: k for k, v in WIND_MODELS.items()}
    for score in result.pick("model"):
        m = names[score.name]
        assert score.caught == sum(r[1][m] >= limit for r in windy)
        assert score.mean_error == pytest.approx(sum(abs(r[1][m] - r[0]) for r in rows) / len(rows))
