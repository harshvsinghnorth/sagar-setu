"""Deterministic time windows in IST → UTC. The planner turns phrases into these."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")

DayPart = Literal["now", "early_morning", "morning", "afternoon", "evening", "night", "all_day"]
Day = Literal["today", "tomorrow", "day_after"]

# Local hours, [start, end). Small-craft trips typically leave before dawn.
# "now" is not here: it is the next NOW_HOURS from the current hour.
DAY_PARTS: dict[DayPart, tuple[int, int]] = {
    "early_morning": (3, 8),
    "morning": (5, 12),
    "afternoon": (12, 17),
    "evening": (17, 21),
    "night": (21, 27),  # 21:00 → 03:00 next day
    "all_day": (0, 24),
}
NOW_HOURS = 6  # our own choice: about as long as the other parts of the day
# The point forecast covers eight days counted in UTC; six full days ahead are always inside it.
MAX_DAYS_AHEAD = 6


def utcnow() -> datetime:
    """The clock every question is read against. Tests freeze it to the snapshot's day."""
    return datetime.now(UTC)


def part_or_default(day: Day, stated: DayPart | None) -> DayPart:
    """The part of the day a question is about when it does not name one. "Today" and "now" are
    the hours just ahead; asked in the afternoon, they used to be answered with tomorrow."""
    return stated or ("now" if day == "today" else "morning")


def named_window(
    day: Day = "tomorrow",
    part: DayPart = "morning",
    now: datetime | None = None,
    *,
    days: int | None = None,
    start_hour: int | None = None,
    hours: int | None = None,
) -> tuple[datetime, datetime]:
    """UTC (start, end) for e.g. ("tomorrow", "morning") in Indian Standard Time.

    `days` (0 = today) replaces `day` when the question named a weekday or a date, and
    `start_hour` replaces `part` when it named a clock time (tools/when.py)."""
    now_ist = (now or utcnow()).astimezone(IST)
    if start_hour is not None:
        offset = {"today": 0, "tomorrow": 1, "day_after": 2}[day] if days is None else days
        base = now_ist.replace(hour=0, minute=0, second=0, microsecond=0)
        start = base + timedelta(days=offset, hours=start_hour)
        end = start + timedelta(hours=hours or NOW_HOURS)
        if offset == 0 and end <= now_ist:
            start, end = start + timedelta(days=1), end + timedelta(days=1)
        return start.astimezone(UTC), end.astimezone(UTC)
    if part == "now":
        if day == "today" and not days:
            start = now_ist.replace(minute=0, second=0, microsecond=0)
            return start.astimezone(UTC), (start + timedelta(hours=NOW_HOURS)).astimezone(UTC)
        part = "morning"  # "now" on another day means nothing
    offset = {"today": 0, "tomorrow": 1, "day_after": 2}[day] if days is None else days
    base = now_ist.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=offset)
    h0, h1 = DAY_PARTS[part]
    start, end = base + timedelta(hours=h0), base + timedelta(hours=h1)
    if offset == 0 and end <= now_ist:  # the part has passed; roll to tomorrow honestly
        start, end = start + timedelta(days=1), end + timedelta(days=1)
    return start.astimezone(UTC), end.astimezone(UTC)


def is_morning(start: datetime, end: datetime, hours: tuple[int, int]) -> bool:
    """Does the whole window lie between these hours of one day, in India?"""
    s, e = start.astimezone(IST), end.astimezone(IST)
    first, last = hours
    noon = s.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(hours=last)
    return s.hour >= first and e <= noon


def describe_window(start: datetime, end: datetime) -> str:
    s, e = start.astimezone(IST), end.astimezone(IST)
    return f"{s:%a %d %b %H:%M}–{e:%H:%M} IST"


def days_ahead(start: datetime, now: datetime | None = None) -> int:
    """How many calendar days ahead, in India, a window starts."""
    return (start.astimezone(IST).date() - (now or utcnow()).astimezone(IST).date()).days
