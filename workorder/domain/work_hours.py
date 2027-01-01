"""担い手の勤務時間と、その計算（入出力の無い関数）。

時刻は瞬間で比べる。時計の切り替わりでは、次のように読む。
- 飛ばされて存在しない時刻は、切り替わりの瞬間とみなす。
- 2 回ある時刻は、1 回目とみなす。
"""
from __future__ import annotations

from collections.abc import Iterator
from datetime import date, datetime, time, timedelta, timezone
from enum import StrEnum
from functools import lru_cache
from typing import Annotated, Self
from zoneinfo import ZoneInfo, available_timezones

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

_DAY = timedelta(days=1)


class Weekday(StrEnum):
    MON = "mon"
    TUE = "tue"
    WED = "wed"
    THU = "thu"
    FRI = "fri"
    SAT = "sat"
    SUN = "sun"


_WEEKDAYS = list(Weekday)  # date.weekday() の順


@lru_cache(maxsize=1)
def _time_zones() -> frozenset[str]:
    return frozenset(available_timezones() - {"localtime"})  # localtime は動かす機械で変わる


def _check_time_zone(name: str) -> str:
    if name not in _time_zones():
        raise ValueError("must be an IANA time zone name")
    return name


ClockTime = Annotated[str, Field(pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$", description="HH:MM")]


class Shift(BaseModel):
    """1 つの時間帯。終了が開始より前なら、翌日にまたがる。"""
    model_config = ConfigDict(extra="forbid")

    days: list[Weekday] = Field(min_length=1, description="始まる曜日（重複は不可）")
    start: ClockTime
    end: ClockTime

    @model_validator(mode="after")
    def _check(self) -> Self:
        if len(set(self.days)) != len(self.days):
            raise ValueError("days must be unique")
        if self.start == self.end:
            raise ValueError("start and end must be different")
        return self


class WorkHours(BaseModel):
    model_config = ConfigDict(extra="forbid")

    time_zone: Annotated[str, AfterValidator(_check_time_zone)] = Field(description="IANA の時間帯の名前")
    shifts: list[Shift] = Field(description="勤務の時間帯。空なら勤務しない")


def _instant(at: datetime) -> datetime:
    """時差のある時刻を UTC にする。同じ ZoneInfo どうしの比較と引き算は、時計の切り替わりを無視するため。"""
    if at.utcoffset() is None:
        raise ValueError("times must have an offset")
    return at.astimezone(timezone.utc)


def _to_utc(local: datetime, zone: ZoneInfo) -> datetime:
    """時差の無い現地の時刻を UTC にする。"""
    at = local.replace(tzinfo=zone, fold=0).astimezone(timezone.utc)
    if at.astimezone(zone).replace(tzinfo=None) == local:
        return at
    # 飛ばされた時刻。時差が変わる瞬間を、前後から秒の単位で挟んで探す
    before = local.replace(tzinfo=zone, fold=1).astimezone(timezone.utc)
    old = before.astimezone(zone).utcoffset()
    while at - before > timedelta(seconds=1):
        middle = before + timedelta(seconds=(at - before) // timedelta(seconds=2))
        if middle.astimezone(zone).utcoffset() == old:
            before = middle
        else:
            at = middle
    return at


def _spans(hours: WorkHours, since: datetime, until: datetime) -> Iterator[tuple[datetime, datetime]]:
    """since〜until に掛かりうる時間帯を UTC で返す。前後の余分も、重なりも、そのまま含む。"""
    zone = ZoneInfo(hours.time_zone)
    day: date = since.astimezone(zone).date() - 2 * _DAY  # 日をまたぐ時間帯と、丸 1 日飛ばす切り替わりの分
    last = until.astimezone(zone).date()
    while day <= last:
        for shift in hours.shifts:
            if _WEEKDAYS[day.weekday()] in shift.days:
                start, end = time.fromisoformat(shift.start), time.fromisoformat(shift.end)
                end_day = day if start < end else day + _DAY
                yield _to_utc(datetime.combine(day, start), zone), _to_utc(datetime.combine(end_day, end), zone)
        day += _DAY


def is_working(hours: WorkHours, at: datetime) -> bool:
    """ある時刻が勤務時間の中か。開始の時刻は含み、終了の時刻は含まない。"""
    at = _instant(at)
    return any(start <= at < end for start, end in _spans(hours, at, at))


def working_minutes(hours: WorkHours, since: datetime, until: datetime) -> float:
    """2 つの時刻の間に、勤務時間が何分あるか。重なる時間帯は 1 回だけ数える。until が前なら 0。"""
    since, until = _instant(since), _instant(until)
    total, counted = timedelta(), since
    for start, end in sorted(_spans(hours, since, until)):
        start, end = max(start, counted), min(end, until)
        if start < end:
            total += end - start
            counted = end
    return total / timedelta(minutes=1)
