"""The kill switch (G-27, standard §2.13): one database row, live | scripted | off, read per request through a short
cache, flipped by a CLI that audits it, fail-safe to scripted. Runs on SQLite and (npm run test:api:mssql) Azure SQL."""

from __future__ import annotations

import io
import json
import logging

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text

from app import coach_mode
from app.api.maintenance import MAINTENANCE
from app.db import coach_control, open_engine
from app.killswitch import ModeStore, effective_mode
from app.settings import Settings
from app.telemetry import audit
from app.web import create_app
from conftest import H
from test_telemetry import FOLLOW, Model, live_app, model_out, new_session, post
from test_live_coach import reply

CACHE_S = 20.0


class Clock:
    """Stands in for time.monotonic in every replica's ModeStore, so a test moves time without sleeping."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def app_on(db, clock, **kw):
    app = create_app(Settings(db_url=db.url, dist_dir=None, scripted_delay=False, coach_mode_cache_seconds=CACHE_S, **kw))
    return app


def attach_clock(client: TestClient, clock: Clock) -> None:
    client.app.state.mode_store._clock = clock


def flip(db, mode: str, operator: str = "ops-test", default: str = "scripted") -> tuple[str, str]:
    """The operator CLI's own function, on its own engine, as a Job would run it (`default`: its GOAL_COACH_MODE)."""
    engine = open_engine(db.url, auto_migrate=True)
    audit.init(engine)
    try:
        return coach_mode.set_mode(ModeStore(engine, default, 0), mode, operator)
    finally:
        audit.shutdown()


def counted_sf_calls(client: TestClient) -> list:
    calls: list = []
    client.app.state.connectors.sf.http.event_hooks["request"].append(lambda request: calls.append(request.url.path))
    return calls


# -- the rule ------------------------------------------------------------------------------------------


def test_effective_mode_is_live_only_when_both_the_switch_and_the_configuration_say_so():
    assert [effective_mode(s, c) for s in ("live", "scripted", "off") for c in ("live", "scripted")] == ["live", "scripted", "scripted", "scripted", "off", "off"]


# -- read per request, through a cache, with no restart ------------------------------------------------------


def test_three_instances_follow_a_flip_within_the_cache_window_with_no_restart(db):
    clock = Clock()
    with TestClient(app_on(db, clock)) as a, TestClient(app_on(db, clock)) as b, TestClient(app_on(db, clock)) as c:
        replicas = [a, b, c]
        for r in replicas:
            attach_clock(r, clock)
        assert [r.get("/api/health").json()["coach"] for r in replicas] == ["scripted_stub"] * 3  # no row: GOAL_COACH_MODE (scripted)
        assert all(r.get("/api/drafts", headers=H("noor")).status_code == 200 for r in replicas)

        assert flip(db, "off") == ("scripted", "off")  # an operator Job flips it; nothing restarts
        # inside the window a replica may still serve from its cache (that is what the cache is) ...
        clock.now += CACHE_S - 1
        stale = [r.get("/api/drafts", headers=H("noor")).status_code for r in replicas]
        assert stale == [200, 200, 200]
        # ... and past it, every replica serves the maintenance message
        clock.now += 2
        for r in replicas:
            res = r.get("/api/drafts", headers=H("noor"))
            assert res.status_code == 503 and res.json()["detail"] == MAINTENANCE
            assert r.post("/api/coach/sessions", headers=H("noor")).status_code == 503
            assert r.get("/api/health").json() == {"status": "ok", "coach": "off"}  # probes stay up and say so

        assert flip(db, "scripted") == ("off", "scripted")
        clock.now += CACHE_S + 1
        assert [r.get("/api/drafts", headers=H("noor")).status_code for r in replicas] == [200] * 3


def test_the_value_is_cached_so_a_request_is_not_a_database_read(db):
    clock = Clock()
    with TestClient(app_on(db, clock)) as c:
        attach_clock(c, clock)
        reads = []
        from sqlalchemy import event

        event.listen(c.app.state.mode_store.engine, "before_cursor_execute", lambda conn, cur, stmt, *a: reads.append(stmt) if "coach_control" in stmt else None)
        for _ in range(5):
            c.get("/api/drafts", headers=H("noor"))
        assert len(reads) == 1
        clock.now += CACHE_S + 1
        c.get("/api/drafts", headers=H("noor"))
        assert len(reads) == 2


def test_the_cache_window_is_bounded_to_30_seconds():
    with pytest.raises(ValueError):
        Settings(coach_mode_cache_seconds=31)
    with pytest.raises(ValueError):
        Settings(coach_mode_cache_seconds=-1)


# -- fail safe: a read error means scripted, never live --------------------------------------------------------


def test_a_failed_read_means_scripted_never_live(db, caplog):
    engine = open_engine(db.url, auto_migrate=True)
    clock = Clock()
    store = ModeStore(engine, "live", CACHE_S, clock)  # the startup configuration says live
    assert store.current() == "live"  # no row: follow it
    flip_store = ModeStore(engine, "live", 0)
    audit.init(engine)
    try:
        coach_mode.set_mode(flip_store, "live", "ops-test")  # the row now says live too
    finally:
        audit.shutdown()
    clock.now += CACHE_S + 1
    assert store.current() == "live"
    # the database goes away: every read fails
    broken = ModeStore(open_engine("sqlite:///:memory:"), "live", CACHE_S, clock)  # no coach_control table: the read errors
    with caplog.at_level(logging.ERROR, logger="goal_coach.killswitch"):
        assert broken.current() == "scripted"
    assert "serving scripted" in caplog.text and "OperationalError" in caplog.text
    # a value that isn't one of the three is not trusted either
    with engine.begin() as conn:
        conn.execute(text("DROP TABLE coach_control"))
        conn.execute(text("CREATE TABLE coach_control (id INTEGER PRIMARY KEY, mode VARCHAR(16), updated_at DATETIME)") if db.kind == "sqlite" else text("CREATE TABLE coach_control (id INT PRIMARY KEY, mode VARCHAR(16), updated_at DATETIME2)"))
        conn.execute(text("INSERT INTO coach_control (id, mode, updated_at) VALUES (1, 'LIVE!', '2026-01-01')"))
    clock.now += CACHE_S + 1
    assert store.current() == "scripted"


def test_when_the_database_cant_be_read_a_live_configured_app_serves_scripted_and_calls_no_model(db, monkeypatch):
    clock, model = Clock(), Model()
    with TestClient(live_app(db, monkeypatch, model, exporter="none")) as c:
        attach_clock(c, clock)
        c.app.state.mode_store.cache_seconds = CACHE_S
        model.replies += [reply(model_out())]
        sid = new_session(c)  # row absent: follows GOAL_COACH_MODE=live
        assert post(c, sid, {"type": "start"}).status_code == 200 and len(model.bodies) == 1
        # now every read of the switch fails (not the rest of the database)
        monkeypatch.setattr(c.app.state.mode_store, "read", lambda conn: (_ for _ in ()).throw(RuntimeError("db gone")))
        clock.now += CACHE_S + 1
        assert c.get("/api/health").json()["coach"] == "scripted_stub"
        sid2 = new_session(c)
        r = post(c, sid2, {"type": "start"})
        assert r.status_code == 200 and len(model.bodies) == 1  # no second model call: scripted


# -- the three modes on a live-configured app ----------------------------------------------------------------------


def test_live_scripted_and_off_on_a_live_configured_app(db, monkeypatch):
    clock, model = Clock(), Model()
    with TestClient(live_app(db, monkeypatch, model, exporter="none")) as c:
        attach_clock(c, clock)
        sf_calls = counted_sf_calls(c)
        model.replies += [reply(model_out())]
        sid = new_session(c)  # a live session start reads SuccessFactors as the person
        assert post(c, sid, {"type": "start"}).status_code == 200
        assert len(model.bodies) == 1 and sf_calls

        flip(db, "scripted", default="live")
        clock.now += CACHE_S + 1
        assert c.get("/api/health").json()["coach"] == "scripted_stub"
        before_sf, before_model = len(sf_calls), len(model.bodies)
        sid2 = new_session(c)  # scripted: no SuccessFactors read at start, no model call
        assert post(c, sid2, {"type": "start"}).status_code == 200
        assert (len(sf_calls), len(model.bodies)) == (before_sf, before_model)
        # a conversation begun live carries on, scripted, after the flip
        r = post(c, sid, {"type": "start"})
        assert r.status_code == 200 and len(model.bodies) == before_model

        flip(db, "off")
        clock.now += CACHE_S + 1
        for method, path in (("get", "/api/role-context"), ("get", "/api/career-runway/goals"), ("get", "/api/team"), ("post", "/api/coach/sessions"), ("get", "/api/grounding"), ("get", "/api/personas")):
            res = getattr(c, method)(path, headers=H("noor"))
            assert res.status_code == 503 and res.json()["detail"] == MAINTENANCE, path
        assert post(c, sid, {"type": "start"}).status_code == 503
        assert (len(sf_calls), len(model.bodies)) == (before_sf, before_model)  # off: no SuccessFactors call, no model call

        flip(db, "live")
        clock.now += CACHE_S + 1
        assert c.get("/api/health").json()["coach"] == "claude_live"


def test_the_switch_can_never_turn_a_scripted_app_live(db):
    clock = Clock()
    with TestClient(app_on(db, clock)) as c:  # GOAL_COACH_MODE is scripted: no model is configured
        attach_clock(c, clock)
        flip(db, "live")
        clock.now += CACHE_S + 1
        assert c.get("/api/health").json()["coach"] == "scripted_stub"
        assert c.get("/api/personas").json()["coachMode"] == "scripted"


# -- the operator CLI ----------------------------------------------------------------------------------------------


def test_a_flip_writes_one_audit_event_with_the_operator_from_and_to_and_nothing_else(db):
    assert flip(db, "off", "ops-jsmith") == ("scripted", "off")
    assert flip(db, "off", "ops-jsmith") == ("off", "off")  # no change: no event
    assert flip(db, "scripted", "ops-jsmith2") == ("off", "scripted")
    assert db.audit_rows()[-1]["event_type"] == "coach_mode_changed"
    rows = [r for r in db.audit_rows() if r["event_type"] == "coach_mode_changed"]
    assert [json.loads(r["attrs"]) for r in rows] == [
        {"app.operator": "ops-jsmith", "app.coach_mode_from": "scripted", "app.coach_mode_to": "off"},
        {"app.operator": "ops-jsmith2", "app.coach_mode_from": "off", "app.coach_mode_to": "scripted"},
    ]
    assert all(r["session_id"] is None for r in rows)
    assert audit.verify(db.engine(), []).ok  # the chain still verifies with the new event type in it
    with db.engine().connect() as conn:
        assert conn.execute(select(coach_control.c.mode)).scalars().all() == ["scripted"]  # one row, ever


def test_the_flip_and_its_audit_row_commit_or_roll_back_together(db, monkeypatch):
    engine = open_engine(db.url, auto_migrate=True)
    audit.init(engine)
    try:
        store = ModeStore(engine, "scripted", 0)
        monkeypatch.setattr(audit, "emit", lambda *a, **k: (_ for _ in ()).throw(audit.AuditError("x")))
        with pytest.raises(audit.AuditError):
            coach_mode.set_mode(store, "off", "ops-test")
    finally:
        audit.shutdown()
    with engine.connect() as conn:
        assert store.read(conn) is None  # no audit row, no flip


def test_the_first_flip_pins_the_row_even_to_the_default_and_says_so(db):
    assert flip(db, "live", "ops-pin", default="live") == ("live", "live")  # no row yet: the row is created
    assert flip(db, "live", "ops-pin", default="live") == ("live", "live")  # now it exists: nothing to do
    rows = [json.loads(r["attrs"]) for r in db.audit_rows() if r["event_type"] == "coach_mode_changed"]
    assert rows == [{"app.operator": "ops-pin", "app.coach_mode_from": "live", "app.coach_mode_to": "live"}]


def test_the_cli_main(db, monkeypatch):
    monkeypatch.setenv("GOAL_COACH_DB_URL", db.url)  # GOAL_COACH_AUTO_MIGRATE=1 (conftest): the Job's local path
    out, err = io.StringIO(), io.StringIO()
    assert coach_mode.main(["show"], out, err) == 0 and "following GOAL_COACH_MODE" in out.getvalue()
    out = io.StringIO()
    assert coach_mode.main(["set", "off", "--operator", "ops-cli"], out, err) == 0 and "scripted -> off" in out.getvalue()
    out = io.StringIO()
    assert coach_mode.main(["show"], out, err) == 0 and out.getvalue().startswith("coach_mode=off")
    out = io.StringIO()
    assert coach_mode.main(["set", "off", "--operator", "ops-cli"], out, err) == 0 and "off -> off" in out.getvalue()
    assert [json.loads(r["attrs"])["app.operator"] for r in db.audit_rows() if r["event_type"] == "coach_mode_changed"] == ["ops-cli"]
    # an operator label is a short token, never a sentence or an email address
    for bad in ("Jane Smith", "jane@alaskaair.com", "x" * 33, ""):
        assert coach_mode.main(["set", "live", "--operator", bad], io.StringIO(), err) == 2
    assert [r["event_type"] for r in db.audit_rows()].count("coach_mode_changed") == 1


def test_the_probes_stay_up_whatever_the_kill_switch_and_sign_in_say(db):
    """/healthz and /readyz are outside /api: off, sign-in and the CSRF/persona guards never touch them."""
    from test_signin import app_on as signin_app

    flip(db, "off")
    with TestClient(signin_app(db, None, coach_mode_cache_seconds=0), base_url="https://testserver") as c:
        assert c.get("/api/health").json()["coach"] == "off" and c.get("/api/drafts").status_code == 503
        assert c.get("/healthz").status_code == 200
        assert c.get("/readyz").status_code == 200 and c.get("/readyz").json() == {"status": "ready"}
        assert c.get("/healthz", headers=H("noor")).status_code == 200  # not even the persona header guard applies out here
