"""SuccessFactors OData v2 wire format: pure functions, shared by the live client and the fake.

Source: SAP SuccessFactors API Reference Guide (OData V2), 2H 2026. Page numbers are the guide's.
- Envelopes: one entity is `{"d": {...}}`; a collection is `{"d": {"results": [...], "__next": url}}`
  (p.666-667). Follow `__next` exactly as given (p.138).
- Dates: Edm.DateTime is `/Date(ms)/`; DateTimeOffset adds the offset in *minutes*:
  `/Date(1392046843000-0480)/` is UTC-8 ("Working with Edm.DateTimeOffset Data Type").
- Errors: `{"error": {"code": "...", "message": {"lang": "...", "value": "[COE0018]..."}}}`; the
  specific COE code sits inside `value` (p.172).
- Keys: Int64 keys are written `8049L` in a URL but arrive as the JSON string `"8049"`.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone

_DATE = re.compile(r"^/Date\((-?\d+)([+-]\d+)?\)/$")
_CODE = re.compile(r"^\[([A-Z]{2,}[A-Z0-9_]*\d+)\]")
USER_ID = re.compile(r"^[A-Za-z0-9._@-]{1,100}$")


def parse_datetime(value: str | None) -> datetime | None:
    if not value:
        return None
    m = _DATE.match(value)
    if not m:
        raise ValueError(f"not an OData date: {value!r}")
    when = datetime.fromtimestamp(int(m.group(1)) / 1000, tz=timezone.utc)
    if m.group(2):
        minutes = int(m.group(2))  # signed minutes, not hhmm
        if abs(minutes) >= 24 * 60:
            raise ValueError(f"offset out of range: {value!r}")
        when = when.astimezone(timezone(timedelta(minutes=minutes)))
    return when


def parse_date(value: str | None) -> date | None:
    when = parse_datetime(value)
    return when.date() if when else None


def to_odata_date(d: date) -> str:
    return f"/Date({int(datetime(d.year, d.month, d.day, tzinfo=timezone.utc).timestamp() * 1000)})/"


def results(payload: dict) -> list[dict]:
    d = payload.get("d")
    if isinstance(d, dict) and isinstance(d.get("results"), list):
        return d["results"]
    if isinstance(d, list):  # upsert-style replies
        return d
    raise ValueError("not an OData collection")


def next_link(payload: dict) -> str | None:
    d = payload.get("d")
    return d.get("__next") if isinstance(d, dict) else None


def entity(payload: dict) -> dict:
    d = payload.get("d")
    if not isinstance(d, dict) or "results" in d:
        raise ValueError("not an OData entity")
    return d


def scalar(payload: dict):
    """A function import's value, e.g. getDefaultGoalPlanTemplateId. Read the value, not the key:
    the guide's example uses a different key name from the function (p.2754)."""
    d = payload.get("d")
    if isinstance(d, dict):
        values = [v for k, v in d.items() if not k.startswith("__")]
        if len(values) == 1:
            return values[0]
    return d


def error_code(payload: object) -> tuple[str, str]:
    """(code, short message) from an OData error body. Prefers the COE/LGN code inside the message."""
    if isinstance(payload, dict) and isinstance(payload.get("error"), dict):
        err = payload["error"]
        outer = str(err.get("code") or "UNKNOWN")
        msg = err.get("message")
        value = msg.get("value", "") if isinstance(msg, dict) else str(msg or "")
        m = _CODE.match(value)
        return (m.group(1) if m else outer), outer
    return "UNKNOWN", "unparsed error body"


def quote(value: str) -> str:
    """A string literal for $filter: single quotes doubled."""
    return "'" + value.replace("'", "''") + "'"


def goal_ref(plan_id: int, goal_id: int) -> str:
    """The app's opaque ref for a goal. A goal's identity in SuccessFactors is (plan, id)."""
    return f"G{plan_id}-{goal_id}"


_REF = re.compile(r"^G(\d{1,9})-(\d{1,18})$")


def parse_goal_ref(ref: str) -> tuple[int, int] | None:
    m = _REF.match(ref)
    return (int(m.group(1)), int(m.group(2))) if m else None
