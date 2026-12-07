"""This is a back-office-only demo (SOW; Alaska's 11-06 feedback): nothing frontline is reachable.

A grep-style check over everything a persona can reach: the personas, the coach's config, the mock
SuccessFactors, Graph and Smartsheet data, the Career Runway and theme mocks, the shared Alaska
fixtures and the live-eval cases. A frontline role (flight attendant, crew, gate agent, ramp) or the
old frontline demo people coming back fails here, naming the file and the line.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from app.coach.agent_config import CONFIG
from app.coach.personas import DEFAULT_PERSONA_ID, PERSONAS, get_persona

BACKEND = Path(__file__).resolve().parents[1]
APP = BACKEND / "app"
REPO = BACKEND.parent

FRONTLINE = re.compile(
    r"flight[\s-]*attendants?|\bin-?flight\b|front-?line|\bcamille\b|\bdara\b|\bcrews?\b|\bcrewmembers?\b|gate[\s-]*agents?|\bramp\b",
    re.I,
)

SCANNED = [
    APP / "coach" / "personas.yaml",
    APP / "coach" / "agent_config.yaml",
    APP / "coach" / "live" / "eval.py",
    APP / "coach" / "live" / "instructions.md",
    APP / "sfpoc" / "fakes.py",
    APP / "team" / "mock-goal-themes.json",
    *sorted(APP.glob("connectors/*/fixtures/*.json")),
    *sorted((REPO / "fixtures").glob("*.json")),
]


def _hits(path: Path) -> list[str]:
    return [f"{path.relative_to(REPO)}:{n}: {line.strip()[:100]}" for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1) if FRONTLINE.search(line)]


def test_the_scan_covers_the_files_a_persona_can_reach():
    names = {p.name for p in SCANNED}
    assert {"personas.yaml", "agent_config.yaml", "dataset.json", "team-goals.json", "sheet.json", "columns.json", "mock-goal-themes.json", "eval.py"} <= names


def test_no_frontline_role_or_person_appears_in_personas_fixtures_or_agent_config():
    found = [h for p in SCANNED for h in _hits(p)]
    assert not found, "frontline content is back:\n" + "\n".join(found)


def test_no_persona_user_or_role_family_is_frontline():
    assert not [p.id for p in PERSONAS if FRONTLINE.search(" ".join((p.id, p.role_title, p.role_family, p.division, p.team, p.manager.title)))]
    assert "inflight" not in CONFIG.role_profiles and get_persona("camille") is None and get_persona("dara") is None
    users = json.loads((APP / "connectors" / "successfactors" / "fixtures" / "dataset.json").read_text(encoding="utf-8"))["User"]
    assert not [u["userId"] for u in users if FRONTLINE.search(" ".join(str(u.get(k) or "") for k in ("userId", "title", "department", "division")))]
    assert {u["division"] for u in users} == {"Technology", "People", "Commercial"}


def test_the_default_persona_is_noor_in_data_engineering():
    assert DEFAULT_PERSONA_ID == "noor" and PERSONAS[0].id == "noor"
    noor = get_persona("noor")
    assert (noor.role_title, noor.role_family, noor.division) == ("Data Engineer", "data-engineering", "Technology")
