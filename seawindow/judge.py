"""한 시간을 '가능/주의/중지/모름'으로 판정한다. 바깥과 아무것도 주고받지 않는 순수한 계산이다.

규칙
- 모든 모델이 기준 아래      -> 가능
- 하나라도 기준을 넘음        -> 주의
- 절반 이상이 기준을 넘음     -> 중지
- 예보가 두 개보다 적음       -> 모름 (모르는 것을 '가능'이라고 하지 않는다)

평균 오차가 가장 작은 모델 하나만 믿지 않는 까닭은 성적표 화면(score.py)에 숫자로 나온다.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

MIN_MODELS = 2
HOUR = timedelta(hours=1)


class State(StrEnum):
    OK = "ok"
    CAUTION = "caution"
    STOP = "stop"
    UNKNOWN = "unknown"


# 여러 조건 중 가장 나쁜 것이 그 시간의 판정이 된다. 중지가 확실하면 다른 값을 몰라도 중지다.
_SEVERITY = {State.OK: 0, State.CAUTION: 1, State.UNKNOWN: 2, State.STOP: 3}


@dataclass(frozen=True)
class Limits:
    wind: float | None = None
    gust: float | None = None
    wave: float | None = None

    def items(self) -> list[tuple[str, float]]:
        pairs = (("wind", self.wind), ("gust", self.gust), ("wave", self.wave))
        return [(kind, limit) for kind, limit in pairs if limit is not None]


@dataclass(frozen=True)
class Factor:
    """조건 하나(바람, 돌풍, 파고)에 대한 모델들의 의견."""

    kind: str
    limit: float
    values: Mapping[str, float]

    @property
    def over(self) -> int:
        return sum(value >= self.limit for value in self.values.values())

    @property
    def highest(self) -> float | None:
        return max(self.values.values(), default=None)

    @property
    def state(self) -> State:
        if len(self.values) < MIN_MODELS:
            return State.UNKNOWN
        if self.over == 0:
            return State.OK
        return State.STOP if self.over * 2 >= len(self.values) else State.CAUTION


@dataclass(frozen=True)
class Hour:
    at: datetime  # 이 시각부터 한 시간
    factors: tuple[Factor, ...]
    daylight: bool = True

    @property
    def state(self) -> State:
        if not self.factors:
            return State.UNKNOWN
        return max((f.state for f in self.factors), key=_SEVERITY.__getitem__)

    @property
    def blocker(self) -> Factor | None:
        """판정을 가장 나쁘게 만든 조건. 같으면 기준을 더 크게 넘은 쪽."""
        bad = [f for f in self.factors if f.state in (State.STOP, State.CAUTION)]
        return max(bad, key=lambda f: (_SEVERITY[f.state], (f.highest or 0) / f.limit), default=None)


@dataclass(frozen=True)
class Window:
    """끊기지 않고 작업할 수 있는 시간대. end는 포함하지 않는다."""

    start: datetime
    end: datetime

    @property
    def hours(self) -> int:
        return round((self.end - self.start) / HOUR)


# 모델별 예보값: 모델 이름 -> {시각: 값}
ByModel = Mapping[str, Mapping[datetime, float]]


def judge_hour(at: datetime, limits: Limits, forecasts: Mapping[str, ByModel], daylight: bool = True) -> Hour:
    """at부터 한 시간을 판정한다.

    바람과 파고는 정각의 값이라 시작과 끝 중 큰 쪽을 쓰고, 돌풍은 '직전 한 시간의 최댓값'이라 끝 시각의 값을 쓴다.
    """
    factors = []
    for kind, limit in limits.items():
        values = {}
        for model, series in forecasts.get(kind, {}).items():
            start, end = series.get(at), series.get(at + HOUR)
            if kind == "gust":
                if end is not None:
                    values[model] = end
            elif start is not None and end is not None:
                values[model] = max(start, end)
        factors.append(Factor(kind, limit, values))
    return Hour(at, tuple(factors), daylight)


def find_windows(hours: Sequence[Hour], *, min_hours: int = 1, day_only: bool = False) -> list[Window]:
    """이어진 '가능' 시간을 묶고, 너무 짧은 것은 버린다.

    첫 시간부터 시작하는 시간대는 짧아도 남긴다. 이미 진행 중이라 앞부분이 잘려 보이는 것일 수 있다.
    """
    windows: list[Window] = []
    for hour in hours:
        if hour.state is not State.OK or (day_only and not hour.daylight):
            continue
        if windows and windows[-1].end == hour.at:
            windows[-1] = Window(windows[-1].start, hour.at + HOUR)
        else:
            windows.append(Window(hour.at, hour.at + HOUR))
    return [w for w in windows if w.hours >= min_hours or w.start == hours[0].at]


def ok_hours(windows: Iterable[Window]) -> set[datetime]:
    return {w.start + HOUR * i for w in windows for i in range(w.hours)}
