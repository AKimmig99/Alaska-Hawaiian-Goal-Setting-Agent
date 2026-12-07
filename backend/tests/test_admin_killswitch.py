"""The admin kill switch (R-01, G-27): off unless a PingFederate group is configured; group-gated, CSRF-guarded, audited.
An admin turns the coach off for everyone (no coach session, no turn, no model call; the rest of the app keeps working)
and back on, with no deployment, never past the deployment's configuration and never over the operator's maintenance."""

from __future__ import annotations

import asyncio
import json

import pytest
from fastapi.testclient import TestClient

from app.api.admin import LIVE_NOT_CONFIGURED, MAINTENANCE_ON
from app.api.maintenance import COACH_OFF, MAINTENANCE
from app.coach.live import coach as live
from app.coach.live.state import create_live_session
from app.coach.personas import PERSONAS
from app.coach.state_machine import CoachEvent
from app.llm import make_async_client
from app.telemetry import audit
from conftest import H
from test_killswitch import flip
from test_live_coach import reply
from test_signin import SAFE_ORIGIN, app_on, browser, sign_in
from test_telemetry import ENV, Model, model_out

import httpx2

GROUP = "goal-coach-admins"
URL = "/api/admin/coach-mode"


def admin_app(db, groups, **env):
    app = app_on(db, {"GOAL_COACH_ADMIN_GROUP": GROUP, **env}, coach_mode_cache_seconds=0)
    app.state.mock_idp.extra_claims = {"groups": groups}
    return app


def admin_live_app(db, monkeypatch, model: Model, groups=(GROUP,)):
    """Sign-in, the admin group, and the live coach against a mocked Foundry deployment (every request body kept)."""
    monkeypatch.setenv("GOAL_COACH_MODE", "live")
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    client = make_async_client(ENV, http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(model.handler)), max_retries=0)
    monkeypatch.setattr(live, "make_async_client", lambda env, **_: client)
    return admin_app(db, list(groups))


def modes(db):
    return [json.loads(r["attrs"]) for r in db.audit_rows() if r["event_type"] == "coach_mode_changed"]


def coach_post(c: TestClient, path: str = "/api/coach/sessions", **kw):
    return c.post(path, headers=SAFE_ORIGIN, **kw)


# -- who may use it ------------------------------------------------------------------------------------


def test_without_a_configured_group_the_endpoint_does_not_exist(db):
    with browser(app_on(db)) as c:  # GOAL_COACH_ADMIN_GROUP unset
        sign_in(c)
        assert c.post(URL, json={"mode": "coach_off"}, headers=SAFE_ORIGIN).status_code == 404
        assert c.get(URL).status_code == 404
        assert c.get("/api/me").json()["admin"] is False
    with browser(app_on(db)) as c:
        assert c.post(URL, json={"mode": "coach_off"}, headers=SAFE_ORIGIN).status_code == 404  # not even a 401: there is no route
    assert modes(db) == []


def test_no_session_is_401_and_a_session_without_the_group_is_403(db):
    app = admin_app(db, ["some-other-group"])
    with browser(app) as c:
        assert c.post(URL, json={"mode": "coach_off"}, headers=SAFE_ORIGIN).status_code == 401
        assert c.get(URL).status_code == 401
        sign_in(c)
        assert c.post(URL, json={"mode": "coach_off"}, headers=SAFE_ORIGIN).status_code == 403
        assert c.get(URL).status_code == 403
        assert c.get("/api/me").json()["admin"] is False
    with browser(admin_app(db, [])) as c:  # no groups claim at all
        sign_in(c)
        assert c.post(URL, json={"mode": "coach_off"}, headers=SAFE_ORIGIN).status_code == 403
    assert modes(db) == []


def test_the_demo_has_no_admin_and_no_admin_endpoint(db):
    from app.settings import Settings
    from app.web import create_app

    with TestClient(create_app(Settings(db_url=db.url, dist_dir=None, scripted_delay=False))) as c:  # sign-in off: persona header
        assert c.get("/api/me").json()["admin"] is False
        assert c.post(URL, json={"mode": "coach_off"}, headers=H("noor")).status_code == 404


def test_a_member_is_an_admin_in_me_and_reads_the_state(db):
    with browser(admin_app(db, [GROUP, "other"])) as c:
        sign_in(c)
        assert c.get("/api/me").json()["admin"] is True
        assert c.get(URL).json() == {"mode": "scripted", "serving": "scripted", "liveConfigured": False, "updatedAt": None}


def test_the_group_given_as_a_single_string_claim_also_counts(db):
    with browser(admin_app(db, GROUP)) as c:
        sign_in(c)
        assert c.post(URL, json={"mode": "coach_off"}, headers=SAFE_ORIGIN).status_code == 200


def test_the_mock_provider_offers_an_admin_sign_in_only_when_a_group_is_configured(db):
    with browser(admin_app(db, [])) as c:  # no extra claims: the "as admin" link alone makes the admin
        r = c.get("/api/auth/login", follow_redirects=False)
        page = c.get(r.headers["location"])
        assert "as_admin=1" in page.text
        authorize = c.get(r.headers["location"] + "&login_as=noor&as_admin=1", follow_redirects=False)
        c.get(authorize.headers["location"], follow_redirects=False)
        assert c.get("/api/me").json()["admin"] is True
    with browser(app_on(db)) as c:
        r = c.get("/api/auth/login", follow_redirects=False)
        assert "as_admin" not in c.get(r.headers["location"]).text


# -- turning the coach off and on ----------------------------------------------------------------------


def test_coach_off_stops_the_coach_for_everyone_and_the_rest_keeps_working(db):
    app = admin_app(db, [GROUP])
    with browser(app) as admin, browser(app) as person:
        sign_in(admin, "noor")
        sign_in(person, "imani")
        assert coach_post(person).status_code == 201
        sid = coach_post(person).json()["session"]["id"]

        r = admin.post(URL, json={"mode": "coach_off"}, headers=SAFE_ORIGIN)
        assert r.status_code == 200 and r.json()["mode"] == "coach_off" and r.json()["serving"] == "coach_off"
        assert r.json()["updatedAt"].endswith("Z")

        for c in (person, admin):  # the admin too: nobody can use the coach
            res = coach_post(c)
            assert res.status_code == 503 and res.json()["detail"] == COACH_OFF and res.headers["Retry-After"]
        res = coach_post(person, f"/api/coach/sessions/{sid}/events", json={"event": {"type": "start"}, "pace": "reduced"})
        assert res.status_code == 503 and res.json()["detail"] == COACH_OFF
        assert person.get("/api/personas").json()["coachMode"] == "coach_off"
        assert person.get("/api/health").json()["coach"] == "coach_off"
        for path in ("/api/drafts", "/api/career-runway/goals", "/api/role-context", "/api/personas"):
            assert person.get(path).status_code == 200, path  # goals and drafts still work
        assert admin.get(URL).status_code == 200  # the admin can still see the state

        r = admin.post(URL, json={"mode": "scripted"}, headers=SAFE_ORIGIN)
        assert r.status_code == 200 and r.json()["serving"] == "scripted"
        assert coach_post(person).status_code == 201  # back on, no deployment
    events = modes(db)
    assert [(e["app.coach_mode_from"], e["app.coach_mode_to"]) for e in events] == [("scripted", "coach_off"), ("coach_off", "scripted")]
    assert all(e["app.operator"].startswith("sso-") and "noor" not in e["app.operator"] and len(e["app.operator"]) == 12 for e in events)
    assert audit.verify(db.engine(), []).ok


def test_while_the_coach_is_off_no_model_call_is_made_and_back_on_the_model_answers_again(db, monkeypatch):
    model = Model()
    with browser(admin_live_app(db, monkeypatch, model)) as c:
        sign_in(c)
        status = c.get(URL).json()
        assert status["liveConfigured"] is True and status["serving"] == "live"

        assert c.post(URL, json={"mode": "coach_off"}, headers=SAFE_ORIGIN).status_code == 200
        for _ in range(3):
            assert coach_post(c).status_code == 503
        assert model.bodies == []  # no request ever reached the model

        assert c.post(URL, json={"mode": "live"}, headers=SAFE_ORIGIN).json()["serving"] == "live"
        model.replies.append(reply(model_out()))
        sid = coach_post(c).json()["session"]["id"]
        r = coach_post(c, f"/api/coach/sessions/{sid}/events", json={"event": {"type": "start"}, "pace": "reduced"})
        assert r.status_code == 200 and len(model.bodies) == 1


def test_scripted_keeps_the_coach_on_with_no_model_call(db, monkeypatch):
    model = Model()
    with browser(admin_live_app(db, monkeypatch, model)) as c:
        sign_in(c)
        assert c.post(URL, json={"mode": "scripted"}, headers=SAFE_ORIGIN).json()["serving"] == "scripted"
        sid = coach_post(c).json()["session"]["id"]
        r = coach_post(c, f"/api/coach/sessions/{sid}/events", json={"event": {"type": "start"}, "pace": "reduced"})
        assert r.status_code == 200 and model.bodies == []


def test_the_live_model_client_refuses_on_its_own_when_the_switch_says_no(db, monkeypatch):
    """The second gate: even a coach built before the flip, used by a route that skipped the dependency, makes no call."""
    model = Model()
    with browser(admin_live_app(db, monkeypatch, model)) as c:
        sign_in(c)
        coach = c.app.state.make_coach("reduced")
        assert c.post(URL, json={"mode": "coach_off"}, headers=SAFE_ORIGIN).status_code == 200
        n = iter(range(1000))
        after = asyncio.run(coach.respond(create_live_session(PERSONAS[0]), CoachEvent("start"), lambda: f"m{next(n)}"))
        assert model.bodies == [] and coach.last_outcome.source == "fallback" and coach.last_outcome.reason == "kill_switch"
        assert after.prompt is not None  # the person still gets the scripted reply, not an error


# -- what an admin may not do --------------------------------------------------------------------------


def test_live_is_refused_when_the_deployment_did_not_configure_it(db):
    with browser(admin_app(db, [GROUP])) as c:
        sign_in(c)
        r = c.post(URL, json={"mode": "live"}, headers=SAFE_ORIGIN)
        assert r.status_code == 409 and r.json()["detail"] == LIVE_NOT_CONFIGURED
    assert modes(db) == []


@pytest.mark.parametrize("ask", ["live", "scripted", "coach_off"])
def test_operator_maintenance_can_not_be_changed_by_an_admin(db, ask):
    app = admin_app(db, [GROUP])
    with browser(app) as c:
        flip(db, "off")
        before = len(modes(db))
        sign_in(c)
        assert c.get(URL).json()["mode"] == "off"  # still readable
        r = c.post(URL, json={"mode": ask}, headers=SAFE_ORIGIN)
        assert r.status_code in (409,) and r.json()["detail"] in (MAINTENANCE_ON, LIVE_NOT_CONFIGURED)
        assert c.get("/api/drafts").json()["detail"] == MAINTENANCE  # the whole app stays down
    assert len(modes(db)) == before


def test_setting_the_current_value_is_a_200_that_writes_nothing_after_the_first(db):
    with browser(admin_app(db, [GROUP])) as c:
        sign_in(c)
        assert c.post(URL, json={"mode": "coach_off"}, headers=SAFE_ORIGIN).status_code == 200
        assert c.post(URL, json={"mode": "coach_off"}, headers=SAFE_ORIGIN).status_code == 200
    assert len(modes(db)) == 1


def test_off_an_unknown_mode_or_an_extra_field_is_422(db):
    with browser(admin_app(db, [GROUP])) as c:
        sign_in(c)
        assert c.post(URL, json={"mode": "off"}, headers=SAFE_ORIGIN).status_code == 422  # the operator's alone
        assert c.post(URL, json={"mode": "banana"}, headers=SAFE_ORIGIN).status_code == 422
        assert c.post(URL, json={"mode": "scripted", "extra": 1}, headers=SAFE_ORIGIN).status_code == 422
    assert modes(db) == []


def test_the_endpoint_is_csrf_guarded_and_refuses_the_persona_header(db):
    with browser(admin_app(db, [GROUP])) as c:
        sign_in(c)
        assert c.post(URL, json={"mode": "coach_off"}).status_code == 403  # cookie alone
        assert c.post(URL, json={"mode": "coach_off"}, headers={**SAFE_ORIGIN, "Origin": "https://evil.example"}).status_code == 403
        assert c.post(URL, json={"mode": "coach_off"}, headers={**SAFE_ORIGIN, **H("noor")}).status_code == 400
    assert modes(db) == []


def test_the_admin_flag_is_a_yes_or_no_not_the_claim(db):
    from sqlalchemy import select

    from app.db import server_session

    with browser(admin_app(db, [GROUP, "secret-group-name-77"])) as c:
        sign_in(c)
        with db.engine().connect() as conn:
            stored = " ".join(conn.execute(select(server_session.c.data)).scalars())
    assert '"admin": true' in stored and "secret-group-name-77" not in stored and GROUP not in stored


# -- every coach route has the gate --------------------------------------------------------------------


def test_every_coach_route_carries_the_coach_gate(db):
    """A new coach route that forgets the dependency fails here (the model gate still holds, but the person would get a
    scripted turn instead of the clear 'turned off' message)."""
    from fastapi.routing import APIRoute

    from app.api.maintenance import coach_available
    from app.settings import Settings
    from app.web import create_app

    def walk(routes, prefix=""):  # FastAPI keeps an included router as one entry; look inside it
        for r in routes:
            inner = getattr(r, "original_router", None)
            if inner is not None:
                yield from walk(inner.routes, prefix + getattr(getattr(r, "include_context", None), "prefix", ""))
            elif isinstance(r, APIRoute):
                yield prefix, r

    app = create_app(Settings(db_url=db.url, dist_dir=None, scripted_delay=False))
    coach_routes = [r for prefix, r in walk(app.routes) if (prefix + r.path).startswith("/api/coach") or r.path.startswith("/api/coach")]
    assert coach_routes, "no coach routes found"
    for r in coach_routes:
        assert any(d.call is coach_available for d in r.dependant.dependencies), r.path
