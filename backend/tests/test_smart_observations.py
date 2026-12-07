import json
import re
from dataclasses import asdict, fields

from app.coach.reference import SMART_ELEMENTS
from app.coach.smart_observations import SmartObservation, observe_goal


def test_no_score_anywhere():
    names = {f.name for f in fields(SmartObservation)}
    assert not names & {"score", "total", "passed", "pass", "grade"}
    out = json.dumps([asdict(o) for o in observe_goal("help out more", "", "", None, [])])
    assert not re.search(r"\d\s*(/|of|out of)\s*5\b", out, re.I)
    assert not re.search(r"\bfail|\bscore\b", out, re.I)


def test_missing_elements_are_worth_a_look_never_blocking():
    obs = observe_goal("help out more", "", "", None, [])
    assert {o.status for o in obs} <= {"present", "worth-a-look"}
    assert [o.letter for o in obs if o.status == "worth-a-look"] == ["S", "M", "R", "T"]
    r = next(o for o in obs if o.letter == "R")
    assert "If you are unclear, ask your manager to help clarify how your goals connect to the broader picture." in r.note


def test_definitions_are_verbatim_and_complete_goals_read_present():
    obs = observe_goal("Develop x", "by 50% in Q3", "2027-12-31", "Skills Development", [])
    assert [o.definition for o in obs] == [e["definition"] for e in SMART_ELEMENTS]
    assert all(o.status == "present" for o in obs)
