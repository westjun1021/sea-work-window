"""예보 성적표. '며칠 전 예보'와 '실제 관측'을 같은 시각끼리 맞붙여 채점한다.

적중률만 보면 속는다. 센 바람은 드물어서 늘 "가능"이라고만 답해도 적중률이 아주 높게 나온다.
그래서 센 바람이 분 시간을 몇 시간 잡았는지(caught), 괜히 멈추게 한 시간은 몇 시간인지(false_stop)를 함께 센다.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import Integer, and_, case, cast, func, select
from sqlalchemy.engine import Connection

from .catalog import MODEL_NAME, Station
from .db import lead_forecast, observation

PERIODS = (90, 30, 7)  # 며칠 치를 채점할지 고르는 값
ENOUGH = 0.9  # 이 비율만큼 모이지 않은 예보는 함께 채점하지 않는다


@dataclass(frozen=True)
class Score:
    name: str
    kind: str  # rule | model | baseline
    hours: int
    windy: int  # 실제로 기준 이상 바람이 분 시간
    caught: int  # 그중 미리 멈추라고 한 시간
    false_stop: int  # 바람이 약했는데 멈추라고 한 시간
    mean_error: float | None = None  # 평균 절대 오차 m/s
    bias: float | None = None  # 양수면 실제보다 세게 예보

    @property
    def missed(self) -> int:
        return self.windy - self.caught

    @property
    def accuracy(self) -> float:
        return (self.hours - self.missed - self.false_stop) / self.hours if self.hours else 0.0


@dataclass(frozen=True)
class Report:
    lead_day: int
    limit: float
    first: datetime | None
    last: datetime | None
    strongest: float | None  # 이 기간에 실제로 분 가장 센 바람 m/s
    scores: list[Score]
    waiting: dict[str, int]  # 아직 덜 모인 예보와 모인 시간

    @property
    def hours(self) -> int:
        return self.scores[0].hours if self.scores else 0

    @property
    def windy(self) -> int:
        return self.scores[0].windy if self.scores else 0

    def pick(self, kind: str) -> list[Score]:
        return [s for s in self.scores if s.kind == kind]


def build_report(
    conn: Connection, station: Station, lead_day: int, limit: float, now: datetime, days: int = PERIODS[0]
) -> Report:
    f, o = lead_forecast.c, observation.c
    same_hour = and_(o.station == f.station, o.observed_at == f.valid_at)
    joined = lead_forecast.join(observation, same_hour)
    here = and_(f.station == station.id, f.lead_day == lead_day, f.valid_at >= now - timedelta(days=days))

    # 이제 막 모으기 시작한 예보에 맞추면 비교할 시간이 몇 시간으로 줄어든다. 충분히 모인 것끼리만 채점한다
    # outerjoin은 예보에 실측을 붙이는 순서를 못 바꾸게 하려고 쓴다. 순서를 맡기면 SQLite 3.40은 실측 한 시간마다
    # 예보 90일 치를 다시 뒤져서 100배 느려진다
    hours = select(f.model, func.count(o.wind)).select_from(lead_forecast.outerjoin(observation, same_hour))
    gathered = dict(conn.execute(hours.where(here).group_by(f.model)).all())
    most = max(gathered.values(), default=0)
    ready = sorted(m for m, n in gathered.items() if n and n >= most * ENOUGH)
    known = conn.execute(select(f.model).where(f.station == station.id, f.lead_day == lead_day).distinct()).scalars()
    waiting = {MODEL_NAME.get(m, m): gathered.get(m, 0) for m in known if m not in ready}
    here = and_(here, f.model.in_(ready))

    def count(condition):
        return cast(func.coalesce(func.sum(case((condition, 1), else_=0)), 0), Integer)

    # 시각마다 모델들이 투표한다. 모델이 다 모이지 않은 시각은 누군가에게 유리해질 수 있어 뺀다
    polls = (
        select(
            f.valid_at,
            o.wind.label("actual"),
            func.count().label("models"),
            count(f.wind >= limit).label("over"),
        )
        .select_from(joined)
        .where(here)
        .group_by(f.valid_at, o.wind)
        .cte("polls")
    )
    votes = select(polls).where(polls.c.models == len(ready)).cte("votes")
    v = votes.c
    windy = v.actual >= limit
    total = conn.execute(
        select(
            func.count().label("hours"),
            func.min(v.valid_at).label("first"),
            func.max(v.valid_at).label("last"),
            func.max(v.actual).label("strongest"),
            count(windy).label("windy"),
            count(and_(windy, v.over >= 1)).label("any_caught"),
            count(and_(~windy, v.over >= 1)).label("any_false"),
            count(and_(windy, v.over * 2 >= v.models)).label("half_caught"),
            count(and_(~windy, v.over * 2 >= v.models)).label("half_false"),
        )
    ).one()
    if not total.hours:
        return Report(lead_day, limit, None, None, None, [], waiting)

    scores = [
        Score("하나라도 넘으면 멈춤", "rule", total.hours, total.windy, total.any_caught, total.any_false),
        Score("절반 이상 넘으면 멈춤", "rule", total.hours, total.windy, total.half_caught, total.half_false),
    ]
    by_model = conn.execute(
        select(
            f.model,
            func.count().label("hours"),
            func.avg(func.abs(f.wind - o.wind)).label("mean_error"),
            func.avg(f.wind - o.wind).label("bias"),
            count(o.wind >= limit).label("windy"),
            count(and_(o.wind >= limit, f.wind >= limit)).label("caught"),
            count(and_(o.wind < limit, f.wind >= limit)).label("false_stop"),
        )
        .select_from(joined)
        .where(here, f.valid_at.in_(select(v.valid_at)))
        .group_by(f.model)
    )
    models = [
        Score(
            MODEL_NAME.get(r.model, r.model),
            "model",
            r.hours,
            r.windy,
            r.caught,
            r.false_stop,
            float(r.mean_error),
            float(r.bias),
        )
        for r in by_model
    ]
    scores += sorted(models, key=lambda s: (-s.caught, s.false_stop))
    scores.append(Score("늘 가능하다고 답하기", "baseline", total.hours, total.windy, 0, 0))
    return Report(lead_day, limit, total.first, total.last, total.strongest, scores, waiting)
