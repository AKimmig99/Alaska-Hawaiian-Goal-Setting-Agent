"""/api/team: leaders only, their own chain only, submitted goals only, nothing about usage."""

from __future__ import annotations

import json
import re
import uuid

from app.careerrunway import CareerRunwayUnavailable
from app.coach.role_profiles import role_profile
from conftest import H

PERSON_KEYS = {"ref", "firstName", "lastName", "initials", "roleTitle", "groupId", "submittedGoals", "demoPersona"}
TEAM_GOAL_KEYS = {
    "ref", "planYear", "planName", "description", "category", "measure", "startDate", "dueDate",
    "status", "initiatives", "lastModified",
}
COLUMN_KEYS = {"id", "label", "people", "hidden"}
CELL_KEYS = {"columnId", "people", "share", "hidden"}
FOCUS_KEYS = {"themeId", "label", "people", "total", "share", "text"}
# CON15: nothing in a team response may describe use of the app, or read as a performance signal.
USAGE = re.compile(r"usage|adopt|active|login|session|coach|engag|draft|revision|score|rating|rank|perform|visit|lastSeen", re.I)

KEN_TEAM = {
    "kalani-akana", "arjun-batra", "lior-ben-david", "anouk-de-vries", "noor", "wren-holloway", "desmond-clarke",
    "rohan-pillai", "beatriz-santos", "ilse-varga", "mei-lin-zhou", "felix-amundsen", "zara-qureshi",
}
LEANDRO_TEAM = {"corin-aldous", "yusra-bakr", "noelle-fontaine", "bram-hoekstra", "dmitri-sokolov", "imani"}
RAFAEL_TEAM = {"tamsin", "oskar-lindqvist", "ravi-menon", "kofi-mensah", "astrid-nygaard", "lena-vasquez"}
LEADERS = ("ken", "leandro", "rafael")


def get(client, path, pid):
    return client.get(f"/api/team{path}", headers=H(pid))


def keys(value):
    if isinstance(value, dict):
        for k, v in value.items():
            yield k
            yield from keys(v)
    elif isinstance(value, list):
        for v in value:
            yield from keys(v)


def test_identity_is_required(client):
    for path in ("", "/people/noor", "/insights"):
        assert client.get(f"/api/team{path}").status_code == 401


def test_individual_contributors_have_no_team_views(client):
    for pid in ("noor", "imani", "tamsin"):
        for path in ("", "/people/noor", "/insights"):
            r = get(client, path, pid)
            assert r.status_code == 403 and r.json()["detail"] == "Team views are for people leaders."


def test_each_leader_sees_exactly_their_own_team(client):
    teams = {"ken": KEN_TEAM, "leandro": LEANDRO_TEAM, "rafael": RAFAEL_TEAM}
    for leader, team in teams.items():
        body = get(client, "", leader).json()
        assert {p["ref"] for p in body["people"]} == team, leader
        for other, theirs in teams.items():
            if other != leader:
                assert not theirs & {p["ref"] for p in body["people"]}
        assert body["sourceLabel"] == "Mock Career Runway data" and body["source"] == "mock"
        for p in body["people"]:
            assert set(p) == PERSON_KEYS
    ken = get(client, "", "ken").json()
    assert [g["id"] for g in ken["groups"]] == ["ingestion-streaming", "warehouse-modelling", "data-quality"]
    noor = next(p for p in ken["people"] if p["ref"] == "noor")
    assert noor["demoPersona"] and noor["submittedGoals"] == 2 and noor["lastName"] == "Haddad"
    assert [g["id"] for g in get(client, "", "leandro").json()["groups"]] == ["hr-business-partnering"]
    assert [g["id"] for g in get(client, "", "rafael").json()["groups"]] == ["sales-team"]


def test_roster_is_in_group_order_then_last_name_never_by_goals(client):
    people = get(client, "", "ken").json()["people"]
    order = ["ingestion-streaming", "warehouse-modelling", "data-quality"]
    groups = [p["groupId"] for p in people]
    assert groups == sorted(groups, key=order.index)
    for g in order:
        names = [p["lastName"] for p in people if p["groupId"] == g]
        assert names == sorted(names, key=str.lower)


def test_outside_the_chain_is_not_found(client):
    for pid, ref in (
        ("ken", "imani"), ("ken", "tamsin"), ("ken", "ken"), ("ken", "leandro"), ("leandro", "noor"), ("leandro", "tamsin"),
        ("leandro", "leandro"), ("rafael", "imani"), ("rafael", "noor"), ("ken", "nobody"), ("ken", "bad ref!"),
    ):
        r = get(client, f"/people/{ref}", pid)
        assert r.status_code == 404 and r.json()["detail"] == "That person isn't in your team.", (pid, ref)


def test_a_persons_goals_are_their_submitted_current_goals_without_theme_tags(client):
    body = get(client, "/people/noor", "ken").json()
    assert body["person"]["ref"] == "noor" and body["planYear"] == 2027
    assert [g["ref"] for g in body["goals"]] == ["G7-1011", "G7-1012"]
    for g in body["goals"]:
        assert set(g) == TEAM_GOAL_KEYS and "revision" not in g
        assert "themes" not in g  # tags stay inside the aggregation


def test_drafts_and_revisions_stay_private_to_the_person(client):
    before = (get(client, "/people/noor", "ken").json(), get(client, "/insights", "ken").json(), get(client, "", "ken").json())
    draft = {"description": "Learn the warehouse modelling standards by June.", "measure": "Four model reviews with the data platform team."}
    assert client.put(f"/api/drafts/{uuid.uuid4()}", json=draft, headers=H("noor")).status_code == 200
    goals = client.get("/api/career-runway/goals", headers=H("noor")).json()
    g = goals["periods"][0]["goals"][0]
    body = {k: g[k] for k in ("description", "category", "measure", "startDate", "dueDate", "status", "initiatives")}
    body["status"] = "On Track"
    assert client.put(f"/api/career-runway/goals/{g['ref']}/revision", json=body, headers=H("noor")).status_code == 200
    after = (get(client, "/people/noor", "ken").json(), get(client, "/insights", "ken").json(), get(client, "", "ken").json())
    assert json.dumps(before, sort_keys=True) == json.dumps(after, sort_keys=True)


def test_no_team_response_describes_usage_or_performance(client):
    for pid in LEADERS:
        roster = get(client, "", pid).json()
        responses = [roster, get(client, "/insights", pid).json()]
        responses += [get(client, f"/people/{p['ref']}", pid).json() for p in roster["people"]]
        for r in responses:
            for k in keys(r):
                assert not USAGE.search(k), (pid, k)
        for f in responses[1]["focus"]:
            assert not re.search(r"\bused\b|usage", f["text"], re.I)


def test_insights_shape_and_suppression_markers(client):
    body = get(client, "/insights", "ken").json()
    assert body["basis"] == "people" and body["minPeople"] == 5 and body["tooSmall"] is False
    for c in body["columns"]:
        assert set(c) == COLUMN_KEYS
        assert c["hidden"] in (None, "group-too-small")
    for row in body["rows"]:
        assert set(row["theme"]) == {"id", "label", "description"}
        for cell in row["cells"]:
            assert set(cell) == CELL_KEYS
            assert cell["hidden"] in (True, False)
            if cell["hidden"]:
                assert cell["people"] is None and cell["share"] is None
    for f in body["focus"]:
        assert set(f) == FOCUS_KEYS
    assert body["focus"][0]["label"] == "Technical — AI & data" and body["focus"][0]["share"] == 85


def test_the_hr_and_sales_team_responses_avoid_data_engineering_vocabulary(client):
    data_engineering = re.compile(r"\bSQL\b|pipelines?|data engineer|\bETL\b|data warehouse|streaming|on-call|runbook|\bPython\b", re.I)
    sales_patterns = role_profile("commercial-sales").excluded_patterns
    for pid in ("leandro", "rafael"):
        roster = get(client, "", pid).json()
        texts = [json.dumps(roster)] + [json.dumps(get(client, f"/people/{p['ref']}", pid).json()) for p in roster["people"]]
        insights = get(client, "/insights", pid).json()
        # The theme taxonomy is shared across teams on purpose (an "AI & data" row is the contrast).
        texts.append(json.dumps({k: v for k, v in insights.items() if k != "rows"}))
        for text in texts:
            assert not data_engineering.search(text), pid
            if pid == "rafael":
                assert not any(p.search(text) for p in sales_patterns)


def test_career_runway_down_is_a_plain_503(client):
    class Down:
        source, source_label = "mock", "Mock Career Runway data"

        def goals_for(self, person_ref):
            raise CareerRunwayUnavailable()

        def current_goals_for(self, person_ref):
            raise CareerRunwayUnavailable()

        def goal(self, person_ref, ref):
            raise CareerRunwayUnavailable()

    client.app.state.career_runway_for = lambda _user: Down()
    for path in ("", "/people/noor", "/insights"):
        r = get(client, path, "ken")
        assert r.status_code == 503 and r.json()["detail"] == "Couldn't load your team's goals from Career Runway."


def test_leaders_have_their_own_goals_in_both_periods(client):
    for pid in LEADERS:
        periods = client.get("/api/career-runway/goals", headers=H(pid)).json()["periods"]
        assert [p["planYear"] for p in periods] == [2027, 2026]
        assert len(periods[0]["goals"]) == 2
