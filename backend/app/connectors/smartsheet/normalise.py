"""Smartsheet sheet JSON -> the enterprise plan. Pure; shared by the live client and the mock.

Smartsheet facts (developers.smartsheet.com):
- Columns are resolved by *title* to ids; a configured title that's missing is a schema error, never
  a silently dropped field.
- Rows arrive as a flat list; hierarchy is `parentId`.
- Read a cell's `value`, never require `displayValue` (only some column types return it); an empty
  cell has no `value`.
- Formula errors arrive as values (e.g. "#CIRCULAR REFERENCE"); those rows are rejected and counted.
  Only Smartsheet's documented error tokens count ("Formula error messages", Learning Center), so
  ordinary text that starts with "#" is kept.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from ..errors import SchemaError
from .domain import EnterpriseOutcome, EnterprisePlan, L1Initiative, Milestone, RejectedRow, SourceProvenance

NAME = "smartsheet"
REQUIRED_ROLES = ("item", "ref", "type")
FORMULA_ERRORS = frozenset({
    "#BLOCKED", "#BOOLEAN EXPECTED", "#CALCULATING", "#CIRCULAR REFERENCE", "#CONTACT EXPECTED",
    "#DATE EXPECTED", "#DIVIDE BY ZERO", "#IMBALANCED", "#INCORRECT ARGUMENT SET",
    "#INVALID COLUMN VALUE", "#INVALID DATA TYPE", "#INVALID REF", "#INVALID OPERATION",
    "#INVALID VALUE", "#NESTED CRITERIA", "#NO MATCH", "#OVERFLOW", "#PERMISSION ERROR", "#REF",
    "#UNPARSEABLE", "#UNSUPPORTED CROSS-SHEET FORMULA",
})


def is_formula_error(value: object) -> bool:
    return isinstance(value, str) and value.strip().upper() in FORMULA_ERRORS


@dataclass(frozen=True)
class SourceRecord:
    row_key: str
    parent_key: str | None
    fields: dict[str, object]


def resolve_columns(columns: list[dict], titles: dict[str, str]) -> dict[str, int]:
    """Role -> column id. Missing required titles raise; missing optional ones are left out."""
    by_title = {c.get("title"): c["id"] for c in columns}
    out: dict[str, int] = {}
    missing: list[str] = []
    for role, title in titles.items():
        if title in by_title:
            out[role] = by_title[title]
        elif role in REQUIRED_ROLES:
            missing.append(title)
    if missing:
        raise SchemaError(NAME, None, "missing-columns", f"the sheet has no column titled {', '.join(repr(m) for m in missing)}")
    return out


def records(rows: list[dict], column_ids: dict[str, int]) -> list[SourceRecord]:
    by_id = {cid: role for role, cid in column_ids.items()}
    out = []
    for row in rows:
        fields: dict[str, object] = {}
        for cell in row.get("cells", []):
            role = by_id.get(cell.get("columnId"))
            if role is not None and "value" in cell:
                fields[role] = cell["value"]
        out.append(SourceRecord(str(row["id"]), str(row["parentId"]) if row.get("parentId") else None, fields))
    return out


def _text(v: object) -> str | None:
    if v is None:
        return None
    s = str(v).strip()
    return s or None


def _date(v: object) -> str | None:
    s = _text(v)
    if not s:
        return None
    try:
        return date.fromisoformat(s[:10]).isoformat()
    except ValueError:
        return None


def build_plan(recs: list[SourceRecord], plan_year: int, provenance: SourceProvenance) -> EnterprisePlan:
    rejected: list[RejectedRow] = []
    good: dict[str, SourceRecord] = {}
    for r in recs:
        bad = next((k for k, v in r.fields.items() if is_formula_error(v)), None)
        if bad:
            rejected.append(RejectedRow(r.row_key, f"formula error in {bad}"))
            continue
        if not _text(r.fields.get("ref")) or not _text(r.fields.get("item")):
            rejected.append(RejectedRow(r.row_key, "missing ref or item"))
            continue
        good[r.row_key] = r

    def kind(r: SourceRecord) -> str:
        return (_text(r.fields.get("type")) or "").lower()

    def ref(r: SourceRecord) -> str:
        return str(_text(r.fields["ref"]))

    def year_ok(r: SourceRecord) -> bool:
        y = r.fields.get("plan_year")
        if y is None or str(y).strip() == "":
            return True
        try:
            return int(float(str(y))) == plan_year
        except ValueError:
            return False

    outcomes: list[EnterpriseOutcome] = []
    for o in (r for r in good.values() if kind(r) == "outcome" and year_ok(r)):
        inits = []
        for i in (r for r in good.values() if kind(r) == "initiative" and r.parent_key == o.row_key):
            ms = tuple(
                Milestone(ref(m), ref(i), str(_text(m.fields["item"])), _text(m.fields.get("quarter")), _date(m.fields.get("finish")), _text(m.fields.get("status")))
                for m in good.values()
                if kind(m) == "milestone" and m.parent_key == i.row_key
            )
            inits.append(
                L1Initiative(
                    ref(i), ref(o), str(_text(i.fields["item"])), _text(i.fields.get("description")), _text(i.fields.get("division")),
                    _text(i.fields.get("accountable_role")), _text(i.fields.get("status")), _date(i.fields.get("finish")), ms,
                )
            )
        outcomes.append(
            EnterpriseOutcome(
                ref(o), str(_text(o.fields["item"])), _text(o.fields.get("description")), _text(o.fields.get("measure")),
                _text(o.fields.get("accountable_role")), _text(o.fields.get("status")), tuple(inits),
            )
        )
    known = {"outcome", "initiative", "milestone"}
    for r in good.values():
        if kind(r) not in known:
            rejected.append(RejectedRow(r.row_key, "unknown type"))
    return EnterprisePlan(plan_year, tuple(outcomes), provenance, tuple(rejected))
