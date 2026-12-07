"""/api/career-runway: filed goals read from SuccessFactors (mock), plus revisions stored here."""

from __future__ import annotations

import dataclasses
import hashlib
import re
import uuid

from app.careerrunway import CareerRunwayUnavailable
from app.connectors.successfactors.fake import DATASET_PATH as MOCK_PATH
from app.drafts import GoalIn
from app.revisions import same_as_filed
from conftest import H
import sf_mock

GOAL_KEYS = {"id", "description", "category", "measure", "startDate", "dueDate", "status", "initiatives", "source", "savedAt"}
FILED_KEYS = {
    "ref", "planYear", "planName", "description", "category", "measure", "startDate", "dueDate",
    "status", "initiatives", "lastModified", "planId", "revision",
}
NOT_FILED = re.compile(r"filed|synced|sent to|updated in Career Runway", re.I)
REF = "G7-1011"


def goals(client, pid="noor"):
    r = client.get("/api/career-runway/goals", headers=H(pid))
    assert r.status_code == 200
    return r.json()


def filed(client, ref=REF, pid="noor"):
    for period in goals(client, pid)["periods"]:
        for g in period["goals"]:
            if g["ref"] == ref:
                return g
    raise AssertionError(ref)


def revision_body(g, **over):
    body = {k: g[k] for k in ("description", "category", "measure", "startDate", "dueDate", "status", "initiatives")}
    body["source"] = "self"
    body.update(over)
    return body


def test_needs_identity(client):
    assert client.get("/api/career-runway/goals").status_code == 401


def test_shape_labels_and_period_order(client):
    body = goals(client)
    assert set(body) == {"source", "sourceLabel", "currentPlanYear", "periods"}
    assert body["source"] == "mock" and "Mock" in body["sourceLabel"]
    years = [p["planYear"] for p in body["periods"]]
    assert years == sorted(years, reverse=True) == [2027, 2026, 2025, 2024]
    assert [p["current"] for p in body["periods"]] == [True, False, False, False]
    assert body["periods"][0]["planName"] == "2027 Delivering Outcomes"
    for p in body["periods"]:
        assert set(p) == {"planYear", "planName", "current", "goals"}
        for g in p["goals"]:
            assert set(g) == FILED_KEYS and g["revision"] is None


def test_people_only_see_and_revise_their_own_goals(client):
    imani_refs = {g.ref for g in sf_mock.own.goals_for("imani")}
    assert not any(g["ref"] in imani_refs for p in goals(client)["periods"] for g in p["goals"])
    imanis = filed(client, "G7-1087", "imani")
    body = revision_body(imanis, status="On Track")
    assert client.put("/api/career-runway/goals/G7-1087/revision", json=body, headers=H("imani")).status_code == 200
    r = client.put("/api/career-runway/goals/G7-1087/revision", json=body, headers=H("noor"))
    assert r.status_code == 404 and r.json()["detail"] == "No such goal in Career Runway."
    assert client.delete("/api/career-runway/goals/G7-1087/revision", headers=H("noor")).status_code == 204
    assert filed(client, "G7-1087", "imani")["revision"] is not None  # untouched


def test_revision_lifecycle_never_changes_the_filed_goal(client):
    fixture_hash = hashlib.sha256(MOCK_PATH.read_bytes()).hexdigest()
    before = filed(client)
    url = f"/api/career-runway/goals/{REF}/revision"

    r = client.put(url, json=revision_body(before), headers=H("noor"))
    assert r.status_code == 422
    assert r.json()["detail"] == "This revision matches what's in Career Runway. Change something before saving."

    changed = revision_body(before, description=before["description"].replace("Keep getting better at", "Get better at"), status="On Track")
    r = client.put(url, json=changed, headers=H("noor"))
    assert r.status_code == 200
    rev = r.json()
    assert set(rev) == GOAL_KEYS | {"revisesRef"} and rev["revisesRef"] == REF and rev["status"] == "On Track"

    again = client.put(url, json={**changed, "measure": "Certification exam passed by June 30."}, headers=H("noor")).json()
    assert again["id"] == rev["id"]

    now = filed(client)
    assert now["revision"]["id"] == rev["id"]
    assert {k: v for k, v in now.items() if k != "revision"} == {k: v for k, v in before.items() if k != "revision"}

    # Revisions are not drafts: not listed, not counted, not reachable through /api/drafts.
    assert client.get("/api/drafts", headers=H("noor")).json() == {"drafts": []}
    for _ in range(5):
        d = {"description": "Develop a steadier on-call routine", "status": "Not Started"}
        assert client.put(f"/api/drafts/{uuid.uuid4()}", json=d, headers=H("noor")).status_code == 200
    assert client.put(f"/api/drafts/{rev['id']}", json={"description": "x"}, headers=H("noor")).status_code == 404
    assert client.delete(f"/api/drafts/{rev['id']}", headers=H("noor")).status_code == 204
    assert filed(client)["revision"] is not None

    assert client.delete(url, headers=H("noor")).status_code == 204
    assert client.delete(url, headers=H("noor")).status_code == 204  # idempotent
    assert filed(client)["revision"] is None
    assert {k: v for k, v in filed(client).items() if k != "revision"} == {k: v for k, v in before.items() if k != "revision"}

    client.put(url, json=changed, headers=H("noor"))
    assert client.post("/api/demo/reset", headers=H("noor")).status_code == 204
    assert filed(client)["revision"] is None
    assert hashlib.sha256(MOCK_PATH.read_bytes()).hexdigest() == fixture_hash


def test_past_periods_are_read_only_and_unknown_refs_are_not_found(client):
    past = filed(client, "G6-1013")
    r = client.put("/api/career-runway/goals/G6-1013/revision", json=revision_body(past, status="On Track"), headers=H("noor"))
    assert r.status_code == 409
    assert r.json()["detail"] == "Past periods are read-only. Use it as a starting point for 2027 instead."
    for ref in ("CR-MOCK-NOPE", "bad ref!", "x" * 65):
        r = client.put(f"/api/career-runway/goals/{ref}/revision", json=revision_body(past), headers=H("noor"))
        assert r.status_code == 404


def test_revisions_get_the_same_reasons_as_drafts(client):
    g = filed(client)
    url = f"/api/career-runway/goals/{REF}/revision"
    r = client.put(url, json=revision_body(g, description="x" * 503), headers=H("noor"))
    assert r.json()["detail"] == "Shorten the Goal Description by 3 characters. Career Runway accepts up to 500."
    r = client.put(url, json=revision_body(g, startDate="2027-12-31", dueDate="2027-01-01"), headers=H("noor"))
    assert r.json()["detail"] == "Start Date must be on or before Due Date."
    r = client.put(url, json=revision_body(g, category="Growth"), headers=H("noor"))
    assert r.status_code == 422


def test_unavailable_career_runway_is_said_plainly_and_drafts_still_work(client):
    class Down:
        source = "mock"
        source_label = "Mock Career Runway data"

        def goals_for(self, person_ref):
            raise CareerRunwayUnavailable

        def current_goals_for(self, person_ref):
            raise CareerRunwayUnavailable

        def goal(self, person_ref, ref):
            raise CareerRunwayUnavailable

    client.app.state.career_runway_for = lambda _user: Down()
    r = client.get("/api/career-runway/goals", headers=H("noor"))
    assert r.status_code == 503
    assert r.json()["detail"] == "Couldn't load your goals from Career Runway. Your drafts are unaffected."
    assert client.get("/api/drafts", headers=H("noor")).status_code == 200


def test_no_message_claims_anything_reached_career_runway(client):
    from app.api import routes
    from app.revisions import UNCHANGED

    for text in (routes.CR_UNAVAILABLE, routes.NO_SUCH_GOAL, routes.PAST_READ_ONLY, UNCHANGED):
        assert not NOT_FILED.search(text), text


def test_initiatives_are_compared_as_a_set():
    filed_goal = dataclasses.replace(sf_mock.own.goals_for("noor")[0], initiatives=("Be Best in Class Operators", "Invest in our People and Culture"))
    g = filed_goal
    reordered = GoalIn(g.description, g.category, g.measure, g.start_date, g.due_date, g.status, tuple(reversed(g.initiatives)), "self", 0)
    assert same_as_filed(reordered, filed_goal)


def test_successfactors_has_no_initiatives_so_adding_one_is_a_change(client):
    g = filed(client)
    assert g["initiatives"] == []  # no documented SuccessFactors property; the UI says so
    r = client.put(f"/api/career-runway/goals/{REF}/revision", headers=H("noor"),
                   json=revision_body(g, initiatives=["Be Best in Class Operators"]))
    assert r.status_code == 200
