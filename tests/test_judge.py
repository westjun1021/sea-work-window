from datetime import UTC, date, datetime, timedelta

from seawindow.config import KST
from seawindow.judge import Factor, Hour, Limits, State, find_windows, judge_hour
from seawindow.sun import daylight

T0 = datetime(2026, 12, 22, 0, tzinfo=UTC)
HOUR = timedelta(hours=1)


def factor(*values: float, limit: float = 10, kind: str = "wind") -> Factor:
    return Factor(kind, limit, {f"m{i}": v for i, v in enumerate(values)})


def test_모두_기준_아래면_가능():
    assert factor(3, 5, 9.9).state is State.OK


def test_하나만_넘어도_주의():
    assert factor(3, 5, 5, 5, 10).state is State.CAUTION


def test_절반_이상_넘으면_중지():
    assert factor(3, 5, 10, 11, 12).state is State.STOP
    assert factor(3, 5, 10, 11).state is State.STOP


def test_예보가_하나뿐이면_모름이지_가능이_아니다():
    assert factor(3).state is State.UNKNOWN
    assert factor().state is State.UNKNOWN


def test_여러_조건_중_가장_나쁜_것을_따른다():
    calm, windy, missing = factor(1, 1), factor(20, 20), factor()
    assert Hour(T0, (calm, windy)).state is State.STOP
    assert Hour(T0, (calm, missing)).state is State.UNKNOWN
    assert Hour(T0, (missing, windy)).state is State.STOP  # 중지가 확실하면 나머지를 몰라도 중지


def test_조건이_없는_작업은_가능이_아니라_모름():
    assert judge_hour(T0, Limits(), {}).state is State.UNKNOWN


def test_바람은_시작과_끝_중_큰_값_돌풍은_끝_값을_본다():
    limits = Limits(wind=10, gust=15)
    forecasts = {
        "wind": {m: {T0: 5, T0 + HOUR: 11} for m in "ab"},
        "gust": {m: {T0: 99, T0 + HOUR: 12} for m in "ab"},  # T0의 돌풍은 직전 한 시간 것이라 상관없다
    }
    hour = judge_hour(T0, limits, forecasts)
    assert [f.state for f in hour.factors] == [State.STOP, State.OK]


def test_다음_시각_예보가_없으면_모름():
    forecasts = {"wind": {m: {T0: 5} for m in "ab"}}
    assert judge_hour(T0, Limits(wind=10), forecasts).state is State.UNKNOWN


def make_hours(pattern: str) -> list[Hour]:
    """'o'는 가능, 'x'는 중지, 'n'은 날씨는 되지만 밤."""
    return [
        Hour(T0 + HOUR * i, (factor(20, 20) if c == "x" else factor(1, 1),), c != "n") for i, c in enumerate(pattern)
    ]


def test_이어진_시간을_묶고_짧은_것은_버린다():
    windows = find_windows(make_hours("xooxoxooo"), min_hours=2)
    assert [(w.start, w.hours) for w in windows] == [(T0 + HOUR, 2), (T0 + HOUR * 6, 3)]


def test_이미_진행_중인_시간대는_짧아도_남긴다():
    assert [w.hours for w in find_windows(make_hours("oxoox"), min_hours=4)] == [1]


def test_낮에만_작업하면_밤에서_끊긴다():
    hours = make_hours("oonnoo")
    assert [w.hours for w in find_windows(hours)] == [6]
    assert [w.hours for w in find_windows(hours, day_only=True)] == [2, 2]


def test_부산_일출_일몰():
    # 한국천문연구원 발표: 2026-12-22 부산 해 뜸 07:28, 해 짐 17:16 안팎
    sunrise, sunset = daylight(date(2026, 12, 22), 35.105, 129.060)
    assert abs(sunrise - datetime(2026, 12, 22, 7, 28, tzinfo=KST)) < timedelta(minutes=3)
    assert abs(sunset - datetime(2026, 12, 22, 17, 16, tzinfo=KST)) < timedelta(minutes=3)
