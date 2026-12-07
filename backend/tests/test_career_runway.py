"""Filed goals as the app reads them from the SuccessFactors connector (mock), and the invented
content behind them."""

from __future__ import annotations

import dataclasses
import json
import re
from datetime import date

import pytest

import sf_mock
from app.careerrunway import CareerRunway, FiledGoal
from app.coach.goal_form import save_block_reason
from app.coach.reference import CATEGORY_VALUES, PLAN_YEAR, STATUSES
from app.coach.role_profiles import role_profile
from app.connectors.successfactors.adapt import SfCareerRunway
from app.connectors.successfactors.fake import DATASET_PATH

STEP_PATTERN = re.compile(r"\b(C|P|AP|L|SL)\d\b|\bEL\b")
cr = sf_mock.own


def everyone() -> list[FiledGoal]:
    return cr.goals_for("noor") + cr.goals_for("imani") + cr.goals_for("tamsin")


def test_every_goal_uses_exact_labels_limits_and_dates_inside_its_plan_window():
    goals = everyone()
    assert goals
    for g in goals:
        assert g.category is None or g.category in CATEGORY_VALUES
        assert g.status in STATUSES
        assert g.initiatives == ()  # SuccessFactors documents no Initiatives property
        assert save_block_reason(g.description, g.measure) is None
        assert g.start_date <= g.due_date
        # Plans are not calendar years: the 2027 plan opens 1 Sept 2026.
        assert g.plan_start <= g.start_date and g.due_date <= g.plan_due
        assert re.fullmatch(r"G\d+-\d+", g.ref) and g.ref == f"G{g.plan_id}-{g.sf_id}"
        assert date.fromisoformat(g.last_modified)
        assert not STEP_PATTERN.search(g.description + " " + g.measure)
    refs = [g.ref for g in goals]
    assert len(refs) == len(set(refs))


def test_the_2027_plan_opens_before_the_calendar_year():
    g = next(g for g in cr.goals_for("noor") if g.plan_year == PLAN_YEAR)
    assert (g.plan_start, g.plan_due, g.plan_name) == ("2026-09-01", "2027-12-31", "2027 Delivering Outcomes")


def test_statuses_fit_the_period_and_each_person_has_both_periods():
    for pid in ("noor", "imani", "tamsin"):
        goals = cr.goals_for(pid)
        current = [g for g in goals if g.plan_year == PLAN_YEAR]
        past = [g for g in goals if g.plan_year < PLAN_YEAR]
        assert 1 <= len(current) <= 2 and past
        assert {g.status for g in current} <= {"Not Started", "On Track"}
        assert {g.status for g in past} <= {"Completed", "On Track", "Deprioritized"}
        # Newest period first.
        assert [g.plan_year for g in goals] == sorted((g.plan_year for g in goals), reverse=True)
    assert not {g.description for g in cr.goals_for("noor")} & {g.description for g in cr.goals_for("imani")}


def test_no_period_has_more_than_three_goals():
    for pid in ("noor", "imani", "tamsin"):
        years = [g.plan_year for g in cr.goals_for(pid)]
        assert max(years.count(y) for y in set(years)) <= 3
        assert sorted(set(years)) == [2024, 2025, 2026, 2027]


def test_hr_and_sales_history_never_uses_data_engineering_vocabulary():
    for pid, family in (("imani", "people-hr"), ("tamsin", "commercial-sales")):
        patterns = role_profile(family).excluded_patterns
        for g in cr.goals_for(pid):
            for text in (g.description, g.measure):
                assert not any(p.search(text) for p in patterns), (g.ref, text)
    assert any(re.search(r"data|pipeline", g.description) for g in cr.goals_for("noor"))


def test_people_only_see_their_own_goals():
    imanis = cr.goals_for("imani")[0].ref
    assert cr.goal("noor", imanis) is None
    assert cr.goal("imani", imanis) is not None
    # A read as Noor for someone outside her chain comes back empty (SuccessFactors' visibility).
    assert sf_mock.career_runway("noor").goals_for("imani") == []
    assert cr.goal("noor", "CR-MOCK-NOPE") is None


def test_filed_goals_cannot_be_changed_and_there_is_no_write_path():
    g = cr.goals_for("noor")[0]
    with pytest.raises(dataclasses.FrozenInstanceError):
        g.description = "changed"  # type: ignore[misc]
    writes = re.compile(r"write|update|save|create|delete|put|post|patch", re.I)
    for cls in (CareerRunway, SfCareerRunway):
        assert not [n for n in vars(cls) if not n.startswith("_") and writes.search(n)]


def test_the_mock_dataset_uses_successfactors_property_names_and_no_people_beyond_the_demo():
    data = json.loads(DATASET_PATH.read_text(encoding="utf-8"))
    for goals in data["Goal"].values():
        for g in goals:
            assert set(g) == {"__metadata", "id", "userId", "type", "flag", "name", "metric", "category", "start", "due", "state", "stateLabel", "lastModified", "modifier"}
            assert re.fullmatch(r"/Date\(\d+\)/", g["start"]) and isinstance(g["id"], str)
    for u in data["User"]:
        # jobCode on everyone, careerStep on the demo people: read at session start for the role card (never sent to the model).
        assert set(u) - {"careerStep"} == {"userId", "firstName", "lastName", "displayName", "title", "department", "division", "status", "managerId", "jobCode"}
