"""Shared formatting and calendar helpers for gym statistics and weekly report views."""

import re
from datetime import date, timedelta
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def zone_for(name: str) -> ZoneInfo:
    """The athlete's zone, UTC when the stored name is unknown (ADR-0014)."""
    try:
        return ZoneInfo(name)
    except ZoneInfoNotFoundError, ValueError:
        return ZoneInfo("UTC")


def monday_of(day: date) -> date:
    """ISO Monday of the week containing `day`."""
    return day - timedelta(days=day.weekday())


def format_number(value: float) -> str:
    """Formats a non-negative metric with spaces as thousands separators."""
    rounded = round(value, 1)
    if rounded.is_integer():
        return f"{int(rounded):,}".replace(",", " ")
    return f"{rounded:,.1f}".replace(",", " ")


def format_signed_int(value: int) -> str:
    """Formats an integer delta with an explicit `+` for positive values."""
    formatted = f"{abs(value):,}".replace(",", " ")
    if value > 0:
        return f"+{formatted}"
    if value < 0:
        return f"-{formatted}"
    return "0"


def format_signed_number(value: float) -> str:
    """Formats a float delta with an explicit `+` for positive values."""
    rounded = round(value, 1)
    if rounded == 0:
        return "0"
    prefix = "+" if rounded > 0 else "-"
    return f"{prefix}{format_number(abs(rounded))}"


def format_distance(meters: float) -> tuple[str, Literal["km", "m"]]:
    """Formats a non-negative distance in `km` (>= 1000 m) or `m`."""
    if meters >= 1000:
        km = round(meters / 1000, 2)
        return f"{km:,.2f}".rstrip("0").rstrip(".").replace(",", " "), "km"
    return f"{round(meters):,}".replace(",", " "), "m"


def format_signed_distance(meters: float) -> tuple[str, Literal["km", "m"]]:
    """Formats a distance delta with an explicit sign and unit."""
    if round(meters) == 0:
        return "0", "m"
    prefix = "+" if meters > 0 else "-"
    amount, unit = format_distance(abs(meters))
    return f"{prefix}{amount}", unit


def format_date_label(day: date, *, spans_years: bool) -> str:
    """Formats a local date in Europe-first day-month order."""
    return f"{day.day} {day.strftime('%b %Y' if spans_years else '%b')}"


def format_duration_parts(minutes: int) -> tuple[int, int]:
    """Splits total minutes into `(hours, remaining_minutes)`."""
    return divmod(minutes, 60)


def format_cardio_duration_parts(seconds: int) -> tuple[int, int, int]:
    """Splits total seconds into `(hours, minutes, remaining_seconds)`."""
    hours, rem = divmod(seconds, 3600)
    minutes, secs = divmod(rem, 60)
    return hours, minutes, secs


def format_signed_duration_min(minutes: int) -> str:
    """Formats a signed minute delta in hours/minutes."""
    if minutes == 0:
        return "0 min"
    prefix = "+" if minutes > 0 else "-"
    hours, rem = divmod(abs(minutes), 60)
    if hours > 0 and rem > 0:
        return f"{prefix}{hours}h {rem}m"
    if hours > 0:
        return f"{prefix}{hours}h"
    return f"{prefix}{rem} min"


def format_signed_cardio_duration(seconds: int) -> str:
    """Formats a signed cardio duration delta in hours/minutes/seconds."""
    if seconds == 0:
        return "0 s"
    prefix = "+" if seconds > 0 else "-"
    hours, minutes, secs = format_cardio_duration_parts(abs(seconds))
    if hours > 0:
        return f"{prefix}{hours}h {minutes}m"
    if minutes > 0:
        return f"{prefix}{minutes} min"
    return f"{prefix}{secs} s"
