"""Patterns and reflections are only ever the person's own: never in team views (CON15)."""

from __future__ import annotations

import json
import re
from pathlib import Path

import sf_mock
from conftest import H

APP = Path(__file__).resolve().parents[1] / "app"


def test_patterns_are_the_callers_own(client):
    body = client.get("/api/career-runway/patterns", headers=H("noor")).json()
    assert set(body) == {"source", "sourceLabel", "basis", "threads"}
    (t,) = body["threads"]
    assert set(t) == {"id", "topic", "planYears", "consecutive", "strength", "currentRef", "sharedWords", "goals"}
    assert set(t["goals"][0]) == {"ref", "planYear", "planName", "description", "status", "current", "highlights"}
    noor_refs = {g.ref for g in sf_mock.own.goals_for("noor")}
    assert all(g["ref"] in noor_refs for g in t["goals"])
    # A person parameter is ignored: Ken sees only his own (empty) result.
    assert client.get("/api/career-runway/patterns?person=noor", headers=H("ken")).json()["threads"] == []
    assert client.get("/api/career-runway/patterns").status_code == 401


def test_team_views_never_carry_patterns_or_reflections(client):
    s = client.post("/api/coach/sessions", headers=H("noor"), json={"reflectOn": "G4-1018"}).json()["session"]
    for e in ({"type": "start"}, {"type": "choose", "optionId": "stalled"}):
        client.post(f"/api/coach/sessions/{s['id']}/events", headers=H("noor"), json={"event": e})
    dumps = "".join(
        json.dumps(client.get(path, headers=H("ken")).json())
        for path in ("/api/team", "/api/team/people/noor", "/api/team/insights")
    )
    past = [g.ref for g in sf_mock.own.goals_for("noor") if g.plan_year in (2024, 2025)]
    assert past
    for needle in ("sharedWords", "threads", "strength", *past, "Talk it through", "come back to"):
        assert needle not in dumps


def test_team_code_does_not_import_patterns_or_reflection():
    files = list((APP / "team").glob("*.py")) + [APP / "api" / "team_routes.py", APP / "api" / "team_schemas.py"]
    for f in files:
        assert not re.search(r"\b(patterns|reflection)\b", f.read_text(encoding="utf-8")), f


def test_a_reflection_writes_nothing_to_the_database(client):
    before = client.get("/api/drafts", headers=H("noor")).json()
    s = client.post("/api/coach/sessions", headers=H("noor"), json={"reflectOn": "G4-1018"}).json()["session"]
    for e in ({"type": "start"}, {"type": "choose", "optionId": "stalled"}, {"type": "choose", "optionId": "no-task"}, {"type": "choose", "optionId": "narrow"}):
        r = client.post(f"/api/coach/sessions/{s['id']}/events", headers=H("noor"), json={"event": e}).json()
    assert r["session"]["step"] == "draft"
    assert client.get("/api/drafts", headers=H("noor")).json() == before
    goals = client.get("/api/career-runway/goals", headers=H("noor")).json()
    assert all(g["revision"] is None for p in goals["periods"] for g in p["goals"])


def test_reflect_sessions_validate_the_pattern(client):
    assert client.post("/api/coach/sessions", headers=H("noor"), json={"reflectOn": "G4-1082"}).status_code == 404  # Imani's thread
    assert client.post("/api/coach/sessions", headers=H("noor"), json={"reflectOn": "nope!"}).status_code == 404
    assert client.post("/api/coach/sessions", headers=H("noor"), json={"reflectOn": "G6-1013"}).status_code == 404
    r = client.post("/api/coach/sessions", headers=H("noor"))
    assert r.status_code == 201 and r.json()["session"]["mode"] == "goal" and r.json()["session"]["reflection"] is None
    r = client.post("/api/coach/sessions", headers=H("noor"), json={"reflectOn": "G4-1018"})
    s = r.json()["session"]
    assert s["mode"] == "reflect" and s["reflection"] == {"threadId": "G4-1018", "targetRef": "G7-1011", "planYears": [2024, 2025, 2026, 2027]}


def test_a_reflect_draft_has_the_same_proposal_shape(client):
    goal = client.post("/api/coach/sessions", headers=H("noor")).json()["session"]
    for e in ({"type": "start"}, {"type": "choose", "optionId": "project"}, {"type": "choose", "optionId": "streaming"}, {"type": "choose", "optionId": "technical"}, {"type": "choose", "optionId": "dq"}, {"type": "choose", "optionId": "incident-reports"}):
        g = client.post(f"/api/coach/sessions/{goal['id']}/events", headers=H("noor"), json={"event": e}).json()
    s = client.post("/api/coach/sessions", headers=H("noor"), json={"reflectOn": "G4-1018"}).json()["session"]
    for e in ({"type": "start"}, {"type": "choose", "optionId": "progress"}, {"type": "choose", "optionId": "independent"}, {"type": "choose", "optionId": "different"}):
        r = client.post(f"/api/coach/sessions/{s['id']}/events", headers=H("noor"), json={"event": e}).json()
    assert set(r["session"]["proposal"]) == set(g["session"]["proposal"])
    bad = client.post(f"/api/coach/sessions/{s['id']}/events", headers=H("noor"), json={"event": {"type": "text", "text": "hi"}}).json()
    assert bad["changed"] is False
