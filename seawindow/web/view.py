"""계산 결과를 화면에 그리기 좋은 모양으로 바꾼다."""

from __future__ import annotations

from dataclasses import dataclass
from itertools import groupby

from .. import words
from ..catalog import MODEL_NAME, WIND_MODELS, Station
from ..config import KST
from ..judge import HOUR, Hour, State
from ..plan import Plan
from ..score import Report
from ..sun import daylight


@dataclass(frozen=True)
class Headline:
    title: str
    detail: str


@dataclass(frozen=True)
class Block:
    column: int  # 0시가 1
    span: int
    state: str  # ok | caution | stop | unknown | night
    index: int  # 몇 번째 시간인지(차트와 맞춘다)
    text: str
    label: str  # 화면을 읽어 주는 프로그램이 쓰는 설명


@dataclass(frozen=True)
class DayRow:
    name: str
    date: str
    blocks: list[Block]


def headline(plan: Plan) -> Headline:
    now, windows = plan.now, plan.windows
    if plan.is_empty:
        return Headline(
            "예보를 아직 받지 못했어요", "처음 켰다면 20초쯤 걸려요. 계속 이 화면이면 수집 상태를 확인하세요."
        )
    if plan.current:
        window = plan.current
        if window.end >= plan.hours[-1].at + HOUR:
            return Headline("지금 작업할 수 있어요", "예보가 나온 3일 뒤까지 계속 이어져요.")
        left = round((window.end - plan.hours[0].at) / HOUR)
        return Headline("지금 작업할 수 있어요", f"{words.until(window.end, now)} {left}시간 이어져요.")
    if windows:
        window = windows[0]
        start = " ".join(words.start_words(window.start, now))
        lasts = f"{words.until(window.end, now)} {window.hours}시간 이어져요."
        return Headline(f"{start}부터 작업할 수 있어요", f"{lasts} {_why_not_now(plan)}".strip())
    reason = f"{words.why(plan.usual_blocker)}." if plan.usual_blocker else ""
    return Headline("3일 안에는 작업할 수 있는 시간이 없어요", reason)


def _why_not_now(plan: Plan) -> str:
    first = plan.hours[0]
    if first.blocker:
        return f"지금은 {words.why(first.blocker)}."
    if plan.day_only and not first.daylight:
        return "지금은 해가 져서 낮 작업 시간이 아니에요."
    return ""


def day_rows(plan: Plan) -> list[DayRow]:
    """72시간을 날짜별 줄로 나누고, 같은 판정이 이어지는 칸을 한 덩어리로 묶는다."""
    rows = []
    for date, group in groupby(enumerate(plan.hours), key=lambda pair: pair[1].at.astimezone(KST).date()):
        blocks = [_block(state, list(run)) for state, run in groupby(group, key=lambda pair: _state(plan, pair[1]))]
        name = words.day_name(plan.hours[blocks[0].index].at, plan.now)
        rows.append(DayRow(name, f"{date.month}/{date.day}({words.WEEKDAYS[date.weekday()]})", blocks))
    return rows


def _block(state: State | str, run: list[tuple[int, Hour]]) -> Block:
    index, first = run[0]
    start = first.at.astimezone(KST)
    name = _state_name(state)
    return Block(
        column=start.hour + 1,
        span=len(run),
        state=str(state),
        index=index,
        text=_block_text(state, len(run)),
        label=f"{words.day(start)} {start:%H}시부터 {len(run)}시간 {name}",
    )


def _block_text(state: State | str, span: int) -> str:
    """칸 안에 적을 말. 좁으면 비워 둔다."""
    if span < 3:
        return ""
    return {State.OK: f"{span}시간", State.STOP: "중지"}.get(state, "")


def _state(plan: Plan, hour: Hour) -> State | str:
    return "night" if plan.day_only and not hour.daylight else hour.state


def _state_name(state: State | str) -> str:
    return words.STATE_NAME.get(state, "밤")


def sun_bar(plan: Plan) -> dict[str, str | float]:
    """해가 떠 있는 시간을 눈금 위에 그리기 위한 값(하루 중 비율)."""
    sunrise, sunset = (
        t.astimezone(KST) for t in daylight(plan.now.astimezone(KST).date(), plan.spot.lat, plan.spot.lon)
    )
    return {
        "from": round((sunrise.hour * 60 + sunrise.minute) / 14.4, 2),
        "to": round((sunset.hour * 60 + sunset.minute) / 14.4, 2),
        "label": f"해 뜸 {sunrise:%H:%M}, 해 짐 {sunset:%H:%M}",
    }


def chart_data(plan: Plan) -> dict:
    """차트와 시간별 표에 쓰는 값. 화면에 이미 나온 판정과 같은 숫자다."""
    factors = []
    for position, (kind, limit) in enumerate(plan.work.limits.items()):
        models = [m for m in MODEL_NAME if any(m in h.factors[position].values for h in plan.hours)]
        factors.append(
            {
                "kind": kind,
                "name": words.KIND_NAME[kind],
                "unit": words.KIND_UNIT[kind],
                "limit": limit,
                "models": [
                    {"name": MODEL_NAME[m], "values": [h.factors[position].values.get(m) for h in plan.hours]}
                    for m in models
                ],
            }
        )
    return {
        "hours": [
            {
                "label": f"{words.day(h.at)} {h.at.astimezone(KST):%H}시",
                "clock": h.at.astimezone(KST).hour,
                "day": words.day(h.at),
                "state": str(_state(plan, h)),
                "stateName": _state_name(_state(plan, h)),
            }
            for h in plan.hours
        ],
        "factors": factors,
    }


def left_out(report: Report) -> list[str]:
    """이만큼 앞선 예보를 내지 않아 채점에서 빠진 기관."""
    known = {s.name for s in report.pick("model")} | report.waiting.keys()
    return [name for name in WIND_MODELS.values() if name not in known]


LEAD_NAME = {1: "하루 전", 2: "이틀 전", 3: "사흘 전"}


def trust(station: Station, reports: list[Report]) -> str:
    """시간표 아래에 적는 말. 이 규칙이 센 바람을 며칠 전에 얼마나 알아냈는지 성적표에서 가져온다."""
    if not reports or not all(r.windy for r in reports):
        return ""
    nearest = reports[0]
    counts = [(r, r.pick("rule")[0].caught) for r in reports]
    found = ", ".join(f"{LEAD_NAME[r.lead_day]}에 {caught}시간" for r, caught in counts)
    text = (
        f"지난 90일 동안 {station.name}에 {words.number(nearest.limit)}m/s\u00a0이상 분 {nearest.windy}시간을 "
        f"이 규칙은 {found} 알아냈어요."
    )
    weak = next((r for r, caught in counts if caught * 2 < r.windy), None)
    if weak:
        text += f" {LEAD_NAME[weak.lead_day].split()[0]} 뒤 칸은 가까워지면 다시 확인하세요."
    return text


def score_headline(report: Report) -> Headline:
    if not report.scores:
        return Headline("채점할 자료를 모으는 중이에요", "처음 켜면 지난 90일 예보와 관측을 받아 와요. 1분쯤 걸려요.")
    models = [s for s in report.pick("model") if s.mean_error is not None]
    closest = min(models, key=lambda s: s.mean_error)
    any_rule = report.pick("rule")[0]
    if not report.windy:
        return Headline(
            f"이 기간에는 {words.number(report.limit)}m/s 이상 분 시간이 없었어요", "바람 기준을 낮춰서 비교해 보세요."
        )
    rule = (
        f"예보 {len(models)}개 중 하나라도 넘으면 멈추는 규칙은 {any_rule.caught}시간을 잡았어요. "
        f"대신 바람이 약한데 멈춘 시간이 {any_rule.false_stop}시간 있었어요."
    )
    # 숫자와 '이상'이 줄바꿈으로 갈라지지 않게 붙여 둔다
    windy = f"{words.number(report.limit)}m/s\u00a0이상 분 {report.windy}시간"
    if closest.missed * 2 < report.windy:
        return Headline(f"평균 오차가 가장 작은 {closest.name}가 {windy} 중 {closest.caught}시간을 잡았어요", rule)
    if not closest.caught:
        return Headline(f"평균 오차가 가장 작은 {closest.name}도 {windy}을 모두 놓쳤어요", rule)
    return Headline(f"평균 오차가 가장 작은 {closest.name}도 {windy} 중 {closest.missed}시간을 놓쳤어요", rule)
