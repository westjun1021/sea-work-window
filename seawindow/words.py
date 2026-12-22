"""화면과 알림에 쓰는 말. 같은 뜻을 한 곳에서만 만든다."""

from __future__ import annotations

from datetime import date, datetime, timedelta

from .config import KST
from .judge import Factor, Limits, State, Window

WEEKDAYS = "월화수목금토일"
KIND_NAME = {"wind": "바람", "gust": "돌풍", "wave": "파고"}
KIND_UNIT = {"wind": "m/s", "gust": "m/s", "wave": "m"}
STATE_NAME = {State.OK: "가능", State.CAUTION: "주의", State.STOP: "중지", State.UNKNOWN: "모름"}


def number(value: float) -> str:
    """15.0은 15로, 1.5는 1.5로."""
    return f"{value:.1f}".removesuffix(".0")


def day(value: datetime | date) -> str:
    """23일(수)"""
    value = value.astimezone(KST).date() if isinstance(value, datetime) else value
    return f"{value.day}일({WEEKDAYS[value.weekday()]})"


def day_name(value: datetime, now: datetime) -> str:
    """오늘, 내일, 모레, 글피. 그 뒤는 날짜."""
    gap = (value.astimezone(KST).date() - now.astimezone(KST).date()).days
    return {0: "오늘", 1: "내일", 2: "모레", 3: "글피"}.get(gap) or day(value)


def stamp(value: datetime) -> str:
    """12/22(화) 19:05"""
    local = value.astimezone(KST)
    return f"{local.month}/{local.day}({WEEKDAYS[local.weekday()]}) {local:%H:%M}"


def start_words(value: datetime, now: datetime) -> tuple[str, str]:
    return day_name(value, now), f"{value.astimezone(KST):%H}시"


def end_words(value: datetime, now: datetime) -> tuple[str, str]:
    """끝나는 때. 자정이면 '내일 00시'보다 '오늘 24시'가 알아보기 쉽다."""
    if value.astimezone(KST).hour == 0:
        return day_name(value - timedelta(hours=1), now), "24시"
    return start_words(value, now)


def until(end: datetime, now: datetime) -> str:
    """내일 17시까지"""
    return " ".join(end_words(end, now)) + "까지"


def span(window: Window, now: datetime) -> str:
    """내일 09시부터 17시까지"""
    start_day, start_clock = start_words(window.start, now)
    end_day, end_clock = end_words(window.end, now)
    end = end_clock if end_day == start_day else f"{end_day} {end_clock}"
    return f"{start_day} {start_clock}부터 {end}까지"


def particle(word: str, with_final: str, without: str) -> str:
    """받침에 맞는 조사를 붙인다. particle('돌풍', '이', '가') -> '돌풍이'"""
    code = ord(word[-1]) - 0xAC00
    has_final = 0 <= code < 11172 and code % 28 != 0
    return word + (with_final if has_final else without)


def why(factor: Factor) -> str:
    """돌풍 예보 4개 중 1개가 기준을 넘어요(최대 16.2m/s, 기준 15m/s)"""
    total, unit = len(factor.values), KIND_UNIT[factor.kind]
    who = f"{total}개가 모두" if factor.over == total else f"{total}개 중 {factor.over}개가"
    size = f"최대 {number(factor.highest or 0)}{unit}, 기준 {number(factor.limit)}{unit}"
    return f"{KIND_NAME[factor.kind]} 예보 {who} 기준을 넘어요({size})"


def limits(limits: Limits) -> str:
    """바람 15m/s, 파고 1.5m"""
    return ", ".join(f"{KIND_NAME[kind]} {number(value)}{KIND_UNIT[kind]}" for kind, value in limits.items())
