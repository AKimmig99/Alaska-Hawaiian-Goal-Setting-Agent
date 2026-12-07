"""Alaska's reference content, read verbatim from fixtures/*.json at import.

Category, initiative and status labels are Career Runway picklists with stable IDs: never
paraphrase them. Annotation keys (those starting with "_") are dropped.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

FIXTURES = Path(__file__).resolve().parents[3] / "fixtures"


def strip_annotations(value: Any) -> Any:
    if isinstance(value, list):
        return [strip_annotations(v) for v in value]
    if isinstance(value, dict):
        return {k: strip_annotations(v) for k, v in value.items() if not k.startswith("_")}
    return value


def load_fixture(name: str) -> Any:
    return strip_annotations(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


_TEMPLATE = load_fixture("career-runway-template.json")
_SMART = load_fixture("smart-guidance.json")
_FRAMEWORK = load_fixture("career-framework.json")

CATEGORIES: list[dict[str, str]] = _TEMPLATE["categories"]
CATEGORY_VALUES: list[str] = [c["value"] for c in CATEGORIES]
STATUSES: list[str] = _TEMPLATE["statuses"]
INITIATIVES: list[str] = _TEMPLATE["initiatives"]
FIELD_LIMITS: dict[str, int] = {
    "description": next(f["maxLength"] for f in _TEMPLATE["fields"] if f["name"] == "Goal Description"),
    "measure": next(f["maxLength"] for f in _TEMPLATE["fields"] if f["name"] == "Measure of Success"),
}

# The goal plan year. Mirrors PLAN_YEAR in src/data/career-runway.ts (a test keeps them equal).
PLAN_YEAR = 2027


def plan_name(year: int = PLAN_YEAR) -> str:
    return f"{year} Delivering Outcomes"


SMART_ELEMENTS: list[dict[str, str]] = _SMART["elements"]
ACTION_VERBS: list[str] = _SMART["specificActionVerbs"]

STAGES: list[dict[str, Any]] = _FRAMEWORK["stages"]


def stage(stage_id: str) -> dict[str, Any]:
    for s in STAGES:
        if s["id"] == stage_id:
            return s
    raise KeyError(stage_id)
