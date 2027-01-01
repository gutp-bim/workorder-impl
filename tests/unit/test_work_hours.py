"""勤務時間の計算。"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError

from workorder.domain.work_hours import WorkHours, is_working, working_minutes

ALL = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
WEEKDAYS = ALL[:5]


def hours(*shifts: tuple, zone: str = "Asia/Tokyo") -> WorkHours:
    return WorkHours(time_zone=zone, shifts=[{"days": d, "start": s, "end": e} for d, s, e in shifts])


def at(text: str) -> datetime:
    """時差が無ければ日本の時刻。2026-12-28 は月曜。"""
    value = datetime.fromisoformat(text)
    return value if value.tzinfo else value.replace(tzinfo=timezone(timedelta(hours=9)))


@pytest.mark.parametrize(("time", "expected"), [
    ("2026-12-28T08:59:59.999999", False), ("2026-12-28T09:00", True), ("2026-12-28T17:59:59", True),
    ("2026-12-28T18:00", False), ("2026-12-27T10:00", False),
    ("2026-12-28T00:00+00:00", True),  # 日本の 9:00
    ("2026-12-27T23:59+00:00", False),
])
def test_edges_of_a_day_shift(time, expected):
    assert is_working(hours((WEEKDAYS, "09:00", "18:00")), at(time)) is expected


@pytest.mark.parametrize(("time", "expected"), [
    ("2027-01-01T21:59", False), ("2027-01-01T22:00", True), ("2027-01-02T00:00", True),
    ("2027-01-02T05:59", True), ("2027-01-02T06:00", False),
    ("2027-01-01T03:00", False),  # 木曜の夜の続きではない
    ("2027-01-02T23:00", False),
])
def test_overnight_shift_belongs_to_the_day_it_starts(time, expected):
    assert is_working(hours((["fri"], "22:00", "06:00")), at(time)) is expected


def test_overnight_shift_across_the_week():
    sunday = hours((["sun"], "22:00", "06:00"))
    assert is_working(sunday, at("2026-12-28T05:00")) and not is_working(sunday, at("2026-12-29T05:00"))
    assert working_minutes(sunday, at("2026-12-28T00:00"), at("2027-01-04T00:00")) == 6 * 60 + 2 * 60


def test_shift_until_midnight():
    evening = hours((["mon"], "18:00", "00:00"))
    assert is_working(evening, at("2026-12-28T23:59")) and not is_working(evening, at("2026-12-29T00:00"))
    assert working_minutes(evening, at("2026-12-28T00:00"), at("2026-12-30T00:00")) == 360


@pytest.mark.parametrize(("since", "until", "expected"), [
    ("2026-12-28T10:00", "2026-12-28T10:30", 30),
    ("2026-12-28T10:00:00", "2026-12-28T10:01:30", 1.5),
    ("2026-12-28T17:30", "2026-12-29T09:30", 60),
    ("2026-12-25T17:00", "2026-12-28T10:00", 120),  # 週末をまたぐ
    ("2026-12-26T00:00", "2026-12-28T00:00", 0),
    ("2026-12-28T10:00", "2026-12-28T10:00", 0),
    ("2026-12-28T12:00", "2026-12-28T10:00", 0),
    ("2026-12-28T00:00", "2027-12-27T00:00", 52 * 5 * 9 * 60),
])
def test_minutes_between(since, until, expected):
    assert working_minutes(hours((WEEKDAYS, "09:00", "18:00")), at(since), at(until)) == expected


@pytest.mark.parametrize("shifts", [
    [(["mon"], "09:00", "13:00"), (["mon"], "12:00", "18:00")],
    [(["mon"], "09:00", "18:00"), (["mon"], "10:00", "11:00"), (["mon"], "17:00", "18:00")],  # 中に含まれる
    [(["mon"], "09:00", "18:00"), (["mon"], "09:00", "18:00")],
    [(["mon"], "09:00", "12:00"), (["mon"], "12:00", "18:00")],  # 隣り合う
])
def test_overlapping_shifts_are_counted_once(shifts):
    for order in (shifts, shifts[::-1]):
        assert working_minutes(hours(*order), at("2026-12-28T00:00"), at("2026-12-29T00:00")) == 540


def test_overnight_shift_overlapping_the_next_morning():
    both = hours((["mon"], "22:00", "06:00"), (["tue"], "05:00", "08:00"))
    assert working_minutes(both, at("2026-12-28T00:00"), at("2026-12-30T00:00")) == 600


def test_round_the_clock():
    always = hours((ALL, "00:00", "12:00"), (ALL, "12:00", "00:00"))
    assert working_minutes(always, at("2026-12-28T00:00"), at("2027-01-04T00:00")) == 7 * 24 * 60


# ── 夏時間 ───────────────────────────────────────────────────────────────────
# ニューヨークでは 2026-03-08 の 2:00 が 3:00 に進み（07:00Z）、2026-11-01 の 2:00 が 1:00 に戻る（06:00Z）

@pytest.mark.parametrize(("day", "start", "end", "expected"), [
    ("2026-03-07", "22:00", "06:00", 7 * 60), ("2026-10-31", "22:00", "06:00", 9 * 60),
    ("2026-03-08", "09:00", "17:00", 8 * 60), ("2026-11-01", "09:00", "17:00", 8 * 60),
    ("2026-03-08", "02:30", "06:00", 3 * 60),  # 無い時刻に始まる：3:00 から
    ("2026-03-08", "02:30", "03:15", 15),
    ("2026-03-08", "00:00", "02:30", 2 * 60),  # 無い時刻に終わる：3:00 まで
    ("2026-03-08", "02:10", "02:50", 0),
    ("2026-11-01", "00:00", "01:30", 90),  # 2 回ある時刻は 1 回目
    ("2026-11-01", "01:30", "03:00", 150),
    ("2026-11-01", "01:15", "01:45", 30),
])
def test_daylight_saving(day, start, end, expected):
    name = ALL[datetime.fromisoformat(day).weekday()]
    since = datetime.fromisoformat(f"{day}T00:00-12:00")
    shift = hours(([name], start, end), zone="America/New_York")
    assert working_minutes(shift, since - timedelta(days=1), since + timedelta(days=2)) == expected


@pytest.mark.parametrize(("since", "until", "expected"), [
    (datetime(2026, 3, 8, 0, 30), datetime(2026, 3, 8, 4, 30), 180),
    (datetime(2026, 11, 1, 0, 30), datetime(2026, 11, 1, 4, 30), 300),
    (datetime(2026, 11, 1, 1, 30), datetime(2026, 11, 1, 1, 30, fold=1), 60),  # 2 回ある時刻の 1 回目から 2 回目
    (datetime(2026, 11, 1, 1, 45), datetime(2026, 11, 1, 1, 15, fold=1), 30),  # 時計の上では戻る
])
def test_range_in_the_same_zone_across_a_clock_change(since, until, expected):
    """勤務時間の内側で切る範囲を、夏時間のある同じ ZoneInfo で渡しても、実際に過ぎた時間を数える。"""
    zone = ZoneInfo("America/New_York")
    since, until = since.replace(tzinfo=zone), until.replace(tzinfo=zone)
    shift = hours((["sun"], "00:00", "06:00"), zone="America/New_York")
    assert working_minutes(shift, since, until) == expected
    assert working_minutes(shift, since.astimezone(timezone.utc), until.astimezone(timezone.utc)) == expected


def test_working_around_a_clock_change():
    late = hours((["sun"], "02:30", "06:00"), zone="America/New_York")
    assert not is_working(late, at("2026-03-08T06:59:59+00:00"))
    assert is_working(late, at("2026-03-08T07:00+00:00"))
    halves = hours((["sun"], "00:00", "01:30"), (["sun"], "01:30", "03:00"), zone="America/New_York")
    assert working_minutes(halves, at("2026-11-01T00:00+00:00"), at("2026-11-02T00:00+00:00")) == 240


def test_clock_change_of_half_an_hour_and_of_a_whole_day():
    # ロード・ハウ島は 30 分だけ進む（2026-10-04 の 2:00 → 2:30）
    lord_howe = hours((["sun"], "01:00", "02:15"), zone="Australia/Lord_Howe")
    assert working_minutes(lord_howe, at("2026-10-02T00:00"), at("2026-10-06T00:00")) == 60
    # サモアには 2011-12-30（金）が無い
    samoa = hours((["fri"], "09:00", "17:00"), zone="Pacific/Apia")
    assert working_minutes(samoa, at("2011-12-28T00:00"), at("2012-01-03T00:00")) == 0


def test_no_shift_and_times_without_an_offset():
    assert working_minutes(hours(), at("2026-12-28T00:00"), at("2027-12-28T00:00")) == 0
    assert not is_working(hours(), at("2026-12-28T00:00"))
    with pytest.raises(ValueError):
        is_working(hours(), datetime(2026, 12, 28))
    for since, until in ((datetime(2026, 12, 28), at("2026-12-29T00:00")),
                         (at("2026-12-28T00:00"), datetime(2026, 12, 29))):
        with pytest.raises(ValueError):
            working_minutes(hours(), since, until)


@pytest.mark.parametrize("bad", [
    {"time_zone": "Asia/Nowhere"}, {"time_zone": ""}, {"time_zone": "Asia"}, {"time_zone": "+09:00"},
    {"time_zone": "../etc/passwd"}, {"time_zone": "/etc/localtime"}, {"time_zone": "localtime"},
    *[{"shifts": [{"days": ["mon"], "start": "09:00", "end": "18:00", **over}]} for over in (
        {"days": []}, {"days": ["mon", "mon"]}, {"days": ["Monday"]}, {"end": "09:00"}, {"start": "9:00"},
        {"end": "24:00"}, {"end": "18:60"}, {"end": "18:00:00"}, {"end": "１８:00"}, {"end": "18:00\n"}, {"break": 1})],
    {"extra": 1},
])
def test_invalid_hours(bad):
    with pytest.raises(ValidationError):
        WorkHours.model_validate({"time_zone": "Asia/Tokyo", "shifts": [], **bad})
