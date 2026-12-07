"""Career Runway's Create Performance Goal rules, mirrored from src/lib/goal-form.ts.

The UI enforces these live; the server enforces them again on save. Over-limit text is
rejected with a reason, never truncated.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date

from .reference import FIELD_LIMITS, PLAN_YEAR

FIELD_LABELS = {"description": "Goal Description", "measure": "Measure of Success"}


def plan_start(year: int = PLAN_YEAR) -> str:
    return f"{year}-01-01"


def plan_end(year: int = PLAN_YEAR) -> str:
    return f"{year}-12-31"


@dataclass(frozen=True)
class LimitCheck:
    count: int
    max: int
    remaining: int
    state: str  # "ok" | "near" | "over"


def check_limit(text: str, field: str) -> LimitCheck:
    """Character count against Career Runway's limit. "near" starts at 90% of the limit."""
    limit = FIELD_LIMITS[field]
    count = len(text)
    state = "over" if count > limit else "near" if count >= limit * 0.9 else "ok"
    return LimitCheck(count, limit, limit - count, state)


def save_block_reason(description: str, measure: str) -> str | None:
    """Why Save is blocked, or None. A description is needed; a measure is not."""
    if description.strip() == "":
        return "Add a Goal Description to save this draft."
    for field, text in (("description", description), ("measure", measure)):
        c = check_limit(text, field)
        if c.state == "over":
            over = -c.remaining
            plural = "" if over == 1 else "s"
            return f"Shorten the {FIELD_LABELS[field]} by {over} character{plural}. Career Runway accepts up to {c.max}."
    return None


# Dates must sit near the plan year; anything else is almost certainly a typo.
DATE_YEAR_MIN = PLAN_YEAR - 1
DATE_YEAR_MAX = PLAN_YEAR + 2
_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _parse(value: str, label: str) -> tuple[date | None, str | None]:
    # Same order as dateReason in src/lib/goal-form.ts: shape, then year range, then calendar.
    # The year comes from the text, because date.fromisoformat rejects year 0 outright.
    if value == "":
        return None, None
    if not _ISO_DATE.match(value):
        return None, f"{label} must be a date (YYYY-MM-DD)."
    if not DATE_YEAR_MIN <= int(value[:4]) <= DATE_YEAR_MAX:
        return None, f"{label} must fall between {DATE_YEAR_MIN} and {DATE_YEAR_MAX}."
    try:
        return date.fromisoformat(value), None
    except ValueError:
        return None, f"{label} must be a date (YYYY-MM-DD)."


def date_block_reason(start_date: str, due_date: str) -> str | None:
    """Why the dates block Save, or None. Mirrors dateBlockReason in src/lib/goal-form.ts."""
    start, reason = _parse(start_date, "Start Date")
    if reason:
        return reason
    due, reason = _parse(due_date, "Due Date")
    if reason:
        return reason
    if start and due and start > due:
        return "Start Date must be on or before Due Date."
    return None
