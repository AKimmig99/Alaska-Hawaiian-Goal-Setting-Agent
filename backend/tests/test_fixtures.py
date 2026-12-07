import re
from pathlib import Path

from app.coach import reference as r


def test_reference_is_the_stripped_fixtures():
    t = r.load_fixture("career-runway-template.json")
    assert r.CATEGORIES == t["categories"]
    assert r.STATUSES == t["statuses"] == ["Not Started", "On Track", "Completed", "Deprioritized"]
    assert r.INITIATIVES == t["initiatives"]
    assert len(r.CATEGORIES) == 3 and len(r.INITIATIVES) == 4
    assert r.FIELD_LIMITS == {"description": 500, "measure": 1000}
    s = r.load_fixture("smart-guidance.json")
    assert r.SMART_ELEMENTS == s["elements"] and len(r.ACTION_VERBS) == 24
    assert [x["id"] for x in r.STAGES] == ["CORE", "PROFESSIONAL", "ADVANCED_PROFESSIONAL", "LEADERSHIP", "SENIOR_LEADERSHIP", "ENTERPRISE_LEADERSHIP"]
    assert "_provenance" not in r.load_fixture("career-framework.json")


def test_plan_year_matches_the_ui():
    ts = (Path(__file__).resolve().parents[2] / "src" / "data" / "career-runway.ts").read_text()
    m = re.search(r"PLAN_YEAR = (\d{4})", ts)
    assert m and int(m.group(1)) == r.PLAN_YEAR
    assert r.plan_name() == f"{r.PLAN_YEAR} Delivering Outcomes"
