"""Parse the team-goals workbook (.xlsx) locally. Pure; shared by the live client and the mock.

Why locally: the Excel Workbook API (usedRange, table rows, sessions) is documented as delegated
only ("Application: Not supported"), and this read runs as an unattended job. The documented
app-only route is to download the file and parse it here.

Only mapped headers are read; any other column (names, emails, ratings) is dropped before the
snapshot. Dates may arrive as real dates or as Excel serial numbers (base 1899-12-30).
"""

from __future__ import annotations

import io
from datetime import date, datetime, timedelta

from openpyxl import load_workbook

from ..errors import SchemaError
from ..smartsheet.domain import RejectedRow
from .domain import TeamGoal

NAME = "graph"
REQUIRED = ("level", "division", "plan_year", "title")
EXCEL_EPOCH = date(1899, 12, 30)
LEVELS = {"division", "team"}


def excel_date(value: object) -> str | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, (int, float)):
        return (EXCEL_EPOCH + timedelta(days=int(value))).isoformat()
    try:
        return date.fromisoformat(str(value)[:10]).isoformat()
    except ValueError:
        return None


def _text(v: object) -> str | None:
    if v is None:
        return None
    s = str(v).strip()
    return s or None


def parse_workbook(data: bytes, columns: dict[str, str], *, sheet_name: str | None, plan_year: int, item_id: str, source_url: str, source_modified: str | None) -> tuple[list[TeamGoal], list[RejectedRow]]:
    wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    try:
        ws = wb[sheet_name] if sheet_name else wb.worksheets[0]
        rows = ws.iter_rows(values_only=True)
        header = next(rows, None)
        if header is None:
            raise SchemaError(NAME, None, "empty", "the workbook's first sheet is empty")
        index = {str(h).strip(): i for i, h in enumerate(header) if h is not None}
        col: dict[str, int] = {}
        missing = []
        for role, title in columns.items():
            if title in index:
                col[role] = index[title]
            elif role in REQUIRED:
                missing.append(title)
        if missing:
            raise SchemaError(NAME, None, "missing-columns", f"the workbook has no column titled {', '.join(repr(m) for m in missing)}")
        goals: list[TeamGoal] = []
        rejected: list[RejectedRow] = []
        for n, row in enumerate(rows, start=2):
            get = lambda role: row[col[role]] if role in col and col[role] < len(row) else None  # noqa: E731
            if all(v is None or v == "" for v in row):
                continue
            key = f"{item_id}:{ws.title}:{n}"
            level = (_text(get("level")) or "").lower()
            title, division = _text(get("title")), _text(get("division"))
            try:
                year = int(float(str(get("plan_year"))))
            except ValueError:
                rejected.append(RejectedRow(key, "plan year is not a number"))
                continue
            if level not in LEVELS or not title or not division:
                rejected.append(RejectedRow(key, "missing level, division or goal"))
                continue
            if year != plan_year:
                continue  # another year's row: not an error, just not this plan
            goals.append(
                TeamGoal(
                    source_ref=key,
                    level=level,
                    division=division,
                    team=_text(get("team")),
                    plan_year=year,
                    title=title,
                    description=_text(get("description")),
                    initiative=_text(get("initiative")),
                    enterprise_outcome=_text(get("enterprise_outcome")),
                    last_reviewed=excel_date(get("last_reviewed")),
                    source_url=source_url,
                    source_modified=source_modified,
                )
            )
        return goals, rejected
    finally:
        wb.close()
