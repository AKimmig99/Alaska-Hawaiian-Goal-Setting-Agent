"""/api/grounding and /api/connectors/status: what each person's goals can connect to, and where it
came from. No people, no usage, mock sources say so."""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.identity import LIVE_NEEDS_SSO
from app.settings import Settings
from app.web import create_app
from sf_keys import live_sf_env
from conftest import H

GROUNDING_KEYS = {"division", "team", "enterprise", "teamGoals", "sources"}
# CON15 / privacy: none of these may appear anywhere in a grounding or status response.
BANNED = {"usage", "session", "sessions", "coach", "draft", "drafts", "revision", "revisions", "score", "scores", "performance", "owner", "email", "name", "personRef", "people", "members"}


def keys(obj) -> set[str]:
    out: set[str] = set()
    if isinstance(obj, dict):
        for k, v in obj.items():
            out.add(k)
            out |= keys(v)
    elif isinstance(obj, list):
        for v in obj:
            out |= keys(v)
    return out


def test_grounding_is_for_the_callers_division_and_team(client):
    g = client.get("/api/grounding", headers=H("noor")).json()
    assert set(g) == GROUNDING_KEYS
    assert (g["division"], g["team"]) == ("Technology", "Data Platform")
    e = g["enterprise"]
    assert e["available"] and e["planYear"] == 2027 and e["rejectedRows"] == 1
    inits = [i for o in e["outcomes"] for i in o["initiatives"]]
    assert inits and all(i["division"] == "Technology" for i in inits)
    t = g["teamGoals"]
    assert t["available"] and t["goals"]
    assert all(x["division"] == "Technology" and (x["level"] == "division" or x["team"] == "Data Platform") for x in t["goals"])
    for pid, division, team in (("tamsin", "Commercial", "Sales team"), ("rafael", "Commercial", "Sales team"), ("imani", "People", "HR business partnering"), ("leandro", "People", "HR business partnering")):
        other = client.get("/api/grounding", headers=H(pid)).json()
        assert (other["division"], other["team"]) == (division, team), pid
        assert all(x["division"] == division and (x["level"] == "division" or x["team"] == team) for x in other["teamGoals"]["goals"])
        assert {i["division"] for o in other["enterprise"]["outcomes"] for i in o["initiatives"]} <= {division}
    sales = client.get("/api/grounding", headers=H("tamsin")).json()
    assert {i["division"] for o in sales["enterprise"]["outcomes"] for i in o["initiatives"]} == {"Commercial"}


def test_grounding_and_status_carry_no_people_or_usage(client):
    for pid in ("noor", "imani", "tamsin", "ken", "leandro", "rafael"):
        assert not keys(client.get("/api/grounding", headers=H(pid)).json()) & BANNED
    assert not keys(client.get("/api/connectors/status").json()) & BANNED
    assert not keys(client.get("/api/team/insights", headers=H("ken")).json().get("teamGoals", {})) & BANNED


def test_status_says_mock_and_never_shows_hosts_or_secrets(client):
    status = client.get("/api/connectors/status").json()["connectors"]
    assert [c["id"] for c in status] == ["successfactors", "smartsheet", "graph"]
    for c in status:
        assert c["mode"] == "mock" and "mock" in c["label"]
    text = str(status)
    assert ".invalid" not in text and "token" not in text.lower() and "secret" not in text.lower()
    assert next(c for c in status if c["id"] == "graph")["label"].endswith("source unconfirmed")
    snaps = [c for c in status if c["read"] == "snapshot"]
    assert snaps and all(c["lastRefreshed"] and c["stale"] is False for c in snaps)


def test_grounding_needs_a_person(client):
    assert client.get("/api/grounding").status_code == 401


def test_a_coach_draft_says_what_it_connects_to(client):
    events = [
        {"type": "start"},
        {"type": "choose", "optionId": "run"},
        {"type": "chooseMany", "optionIds": ["reliability", "incidents", "cost"]},
        {"type": "choose", "optionId": "technical"},
        {"type": "choose", "optionId": "dq"},
        {"type": "choose", "optionId": "freshness"},
    ]
    sid = client.post("/api/coach/sessions", headers=H("noor")).json()["session"]["id"]
    for e in events:
        r = client.post(f"/api/coach/sessions/{sid}/events", json={"event": e}, headers=H("noor"))
    proposal = r.json()["session"]["proposal"]
    lines = [x for x in proposal["provenance"] if x.startswith("Connects to: ")]
    assert len(lines) == 1 and lines[0].endswith("(mock enterprise plan)")


def test_live_successfactors_refuses_the_demo_persona_header(monkeypatch, tmp_path):
    live_sf_env(monkeypatch, tmp_path)
    app = create_app(Settings(db_url=f"sqlite:///{tmp_path}/t.db", dist_dir=None, scripted_delay=False))
    with TestClient(app) as c:
        r = c.get("/api/career-runway/goals", headers=H("noor"))
        assert r.status_code == 503 and r.json()["detail"] == LIVE_NEEDS_SSO
        sf = next(x for x in c.get("/api/connectors/status").json()["connectors"] if x["id"] == "successfactors")
        assert sf["mode"] == "live"
