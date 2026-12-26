"""Date arithmetic for monthly readings (no Home Assistant imports)."""

from __future__ import annotations

import calendar
from datetime import datetime, timedelta

from .api import MeterReading
from .const import SITE_TZ


def month_start(month: int, now: datetime) -> datetime:
    """Start (00:00 KST) of the given month, choosing the year from now.

    The site sends only the month. A month later than the current one
    can only be from last year (e.g. December seen on 1 January).
    """
    local = now.astimezone(SITE_TZ)
    year = local.year if month <= local.month else local.year - 1
    return datetime(year, month, 1, tzinfo=SITE_TZ)


def month_end(start: datetime) -> datetime:
    """Start of the month after the one starting at start."""
    days = calendar.monthrange(start.year, start.month)[1]
    return start + timedelta(days=days)


def projected_month_usage(
    reading: MeterReading, now: datetime, *, precision: int = 1
) -> float | None:
    """Month total if usage continues at the pace so far.

    The app divides by whole days including today, which reads low just
    after midnight; this uses the elapsed time instead. None during the
    first day, when the pace is not meaningful yet.
    """
    if reading.month is None:
        return None
    start = month_start(reading.month, now)
    end = month_end(start)
    if now >= end:
        return reading.month_usage  # the site still shows a finished month
    elapsed = (now - start).total_seconds()
    if elapsed < 86400:
        return None
    return round(reading.month_usage * (end - start).total_seconds() / elapsed, precision)


def previous_month_usage(reading: MeterReading) -> float | None:
    """Usage of the month before the current one, if the history has it."""
    if len(reading.history) < 2:
        return None
    return reading.history[1].usage
