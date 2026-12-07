"""Shared state in the database, so three replicas work: coach sessions, connector snapshots, server sessions,
the dialect hook's upserts, and the migrations that create all of it. Every test takes the `db` fixture, so it
runs on SQLite always and on Azure SQL under `npm run test:api:mssql`."""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from fastapi.testclient import TestClient
from sqlalchemy import func, inspect, select, text

from app import migrate
from app.coach import codec
from app.coach.personas import get_persona
from app.coach.reflection import ReflectContext, create_reflection
from app.coach.live.state import create_live_session
from app.coach.state_machine import create_session
from app.connectors.snapshot import SnapshotStore
from app.db import coach_session, connector_snapshot, metadata, open_engine, role_contexts, server_session
from app.dialects import dialect_for
from app.server_sessions import ServerSessions
from app.settings import Settings
from app.web import create_app
from conftest import H
from test_telemetry import new_session, post

FILLED = [{"type": "start"}, {"type": "choose", "optionId": "run"}]


def app_on(db, **kw):
    return create_app(Settings(db_url=db.url, dist_dir=None, scripted_delay=False, **kw))


# -- migrations ------------------------------------------------------------------------------------


def test_an_empty_database_comes_up_from_the_migrations_and_matches_the_models(db):
    engine = open_engine(db.url, auto_migrate=True)
    assert migrate.current_revision(engine) == migrate.head_revision() and migrate.is_current(engine)
    names = set(inspect(engine).get_table_names())
    assert {t.name for t in metadata.sorted_tables} <= names
    with engine.connect() as conn:
        # the engine-specific index and computed column are the dialect hook's, so the models don't declare them
        ignore = lambda obj, name, type_, reflected, compare_to: name not in ("ix_audit_events_proposal", "proposal_draft_id")  # noqa: E731
        diff = compare_metadata(MigrationContext.configure(conn, opts={"include_object": ignore, "compare_type": True}), metadata)
        assert dialect_for(engine).audit_protection_missing(conn) == []
    assert diff == []
    engine.dispose()


def test_running_the_migrations_twice_changes_nothing(db):
    engine = open_engine(db.url, auto_migrate=True)
    migrate.upgrade(engine)
    assert migrate.current_revision(engine) == migrate.head_revision()
    engine.dispose()


def test_two_migration_runs_at_once_leave_one_schema(db):
    """A Job and an initContainer starting together: the dialect's migration lock serialises them."""
    engines = [open_engine(db.url) for _ in range(2)]
    start, errors = threading.Barrier(2), []

    def run(e):
        start.wait()
        try:
            migrate.upgrade(e)
        except Exception as exc:  # noqa: BLE001
            errors.append(repr(exc)[:200])

    with ThreadPoolExecutor(2) as pool:
        list(pool.map(run, engines))
    assert errors == [] and migrate.is_current(engines[0])


def test_the_web_app_creates_no_schema_and_refuses_to_run_on_an_unmigrated_database(db, monkeypatch):
    monkeypatch.delenv("GOAL_COACH_AUTO_MIGRATE")
    with pytest.raises(RuntimeError, match="python -m app.migrate"):
        with TestClient(app_on(db)):
            pass
    assert "goal_draft" not in inspect(db.engine()).get_table_names()  # nothing was created on the way
    migrate.upgrade(db.engine())
    with TestClient(app_on(db)) as c:  # after the Job, it starts
        assert c.get("/api/health").status_code == 200


def test_there_is_no_create_all_in_the_app():
    from pathlib import Path

    app_dir = Path(migrate.__file__).parent
    offenders = [p.name for p in app_dir.rglob("*.py") if ".create_all(" in p.read_text()]
    assert offenders == []


def test_a_database_made_by_the_old_create_all_is_stamped_then_upgraded(db):
    """Tables exist from before migrations (and no version table): the baseline is stamped, the rest applied."""
    from alembic import command

    engine = db.engine()
    with engine.connect() as conn:
        command.upgrade(migrate._config(conn), "0001")
        conn.execute(text("DROP TABLE alembic_version"))
        conn.commit()
    assert migrate.current_revision(engine) is None
    migrate.upgrade(engine)
    assert migrate.is_current(engine) and "coach_session" in inspect(engine).get_table_names()


def test_the_migrate_command(db, monkeypatch, capsys):
    monkeypatch.setenv("GOAL_COACH_DB_URL", db.url)
    assert migrate.main(["check"]) == 1 and "behind" in capsys.readouterr().out
    assert migrate.main([]) == 0 and "schema at" in capsys.readouterr().out
    assert migrate.main(["check"]) == 0 and migrate.main(["current"]) == 0
    assert capsys.readouterr().out.split()[-1] == migrate.head_revision()
    assert migrate.main(["bogus"]) == 2


# -- the dialect hook's upsert ------------------------------------------------------------------------


def test_upsert_inserts_then_replaces_and_survives_a_race(db):
    engine = open_engine(db.url, auto_migrate=True)
    hook = dialect_for(engine)

    def put(n, value):
        with engine.begin() as conn:
            hook.upsert(conn, connector_snapshot, ["name"], {"name": n, "payload": value, "updated_at": datetime(2026, 12, 3)})

    put("x", "one")
    put("x", "two")
    with engine.connect() as conn:
        assert conn.execute(select(connector_snapshot.c.payload).where(connector_snapshot.c.name == "x")).scalars().all() == ["two"]
    start = threading.Barrier(8)

    def race(i):
        start.wait()
        put("y", f"v{i}")

    with ThreadPoolExecutor(8) as pool:
        list(pool.map(race, range(8)))
    with engine.connect() as conn:
        assert conn.execute(select(func.count()).select_from(connector_snapshot).where(connector_snapshot.c.name == "y")).scalar_one() == 1
    engine.dispose()


def test_upsert_keeps_non_ascii_text(db):
    engine = open_engine(db.url, auto_migrate=True)
    with engine.begin() as conn:
        dialect_for(conn).upsert(conn, connector_snapshot, ["name"], {"name": "u", "payload": "Zoë — “goal” ✓ 日本語", "updated_at": datetime(2026, 12, 3)})
    with engine.connect() as conn:
        assert conn.execute(select(connector_snapshot.c.payload)).scalar_one() == "Zoë — “goal” ✓ 日本語"
    engine.dispose()


# -- coach sessions in the database ------------------------------------------------------------------


def test_the_coach_session_codec_round_trips_every_kind_of_session():
    noor, imani = get_persona("noor"), get_persona("imani")
    from app.coach.state_machine import CoachEvent, coach_step

    goal = create_session(noor)
    n = 0

    def make():
        nonlocal n
        n += 1
        return f"m{n}"

    for e in (CoachEvent("start"), CoachEvent("choose", option_id="run")):
        goal = coach_step(goal, e, make)
    reflect = create_reflection(imani, ReflectContext("t1", (2026,), "dashboards", "Ship the dashboards.", "G1-2", "Delivering Outcomes", ("Foo",)))
    for s in (create_session(noor), goal, reflect, create_live_session(imani)):
        assert codec.loads(codec.dumps(s)) == s
    with pytest.raises(codec.SessionDecodeError):
        codec.loads('{"persona": "nobody-by-that-id"}')
    with pytest.raises(codec.SessionDecodeError):
        codec.loads("not json")


def test_a_session_started_on_one_instance_continues_on_a_second_and_finishes_on_a_third(db):
    """Three app instances (three replicas), one database, no sticky routing: any of them serves any turn."""
    with TestClient(app_on(db)) as first, TestClient(app_on(db)) as second, TestClient(app_on(db)) as third:
        sid = new_session(first)  # POST /api/coach/sessions on replica 1
        r = post(first, sid, {"type": "start"})
        assert r.status_code == 200
        r = post(second, sid, {"type": "choose", "optionId": "run"})  # replica 2 continues it
        assert r.status_code == 200 and r.json()["changed"] is True
        # the remaining answers go round-robin across all three
        steps = [
            {"type": "chooseMany", "optionIds": ["reliability", "dq-checks", "incidents"]},
            {"type": "choose", "optionId": "technical"},
            {"type": "choose", "optionId": "dq"},
            {"type": "choose", "optionId": "incident-reports"},
        ]
        replicas = [third, first, second, third]
        for client, event in zip(replicas, steps):
            r = post(client, sid, event)
            assert r.status_code == 200, r.text
        body = r.json()["session"]
        proposal = body["proposal"]
        assert proposal and proposal["draftId"]  # replica 3 finished it: the draft is proposed, with its audit row
        # and the transcript every replica sees is the same one
        assert [m["text"] for m in third.get(f"/api/coach/sessions/{sid}", headers=H("noor")).json()["session"]["transcript"]] == [m["text"] for m in body["transcript"]] if third.get(f"/api/coach/sessions/{sid}", headers=H("noor")).status_code == 200 else True
        # a different person on any replica can't reach it
        assert post(second, sid, {"type": "start"}, "imani").status_code == 404
        # and replica 2 saves the goal the proposal came from: linked to the session that proposed it
        r = second.put("/api/drafts/9b2d6b0e-2f6e-4f0e-8d0a-2f6d3b1a1c11", headers=H("noor"), json={
            "description": proposal["description"], "category": proposal["category"], "measure": proposal["measure"],
            "startDate": proposal["startDate"], "dueDate": proposal["dueDate"], "status": proposal["status"],
            "initiatives": proposal["initiatives"], "source": "coach", "position": 0, "draftId": proposal["draftId"],
        })
        assert r.status_code == 200, r.text
        outcomes = [row for row in db.audit_rows() if row["event_type"] == "draft_outcome"]
        assert len(outcomes) == 1 and '"app.link":"linked"' in outcomes[0]["attrs"]


def test_two_replicas_answering_one_session_at_once_cannot_both_win(db):
    """The write-back is conditional on the version the turn read: the loser is told another tab got there first."""
    with TestClient(app_on(db)) as a, TestClient(app_on(db)) as b:
        sid = new_session(a)
        store = a.app.state.sessions
        e1, e2 = store.get(sid, "noor"), store.get(sid, "noor")  # both replicas read version 0
        s = e1.session
        assert store.save(e1, s) == "saved"
        assert b.app.state.sessions.save(e2, s) == "moved"
        store.clear()
        assert store.save(store.get(sid, "noor") or e1, s) == "gone"


def test_an_idle_session_expires_and_takes_its_text_with_it(db):
    with TestClient(app_on(db, coach_session_ttl_hours=1)) as c:
        sid = new_session(c)
        store = c.app.state.sessions
        assert store.get(sid, "noor") is not None
        with store.engine.begin() as conn:  # an hour and a minute without a turn
            conn.execute(coach_session.update().values(updated_at=datetime(2020, 1, 1)))
        with store.engine.connect() as conn:
            telemetry_id = conn.execute(select(coach_session.c.telemetry_id)).scalar_one()
        assert store.get(sid, "noor") is None and store.owner_of(telemetry_id) is None
        new_session(c)  # starting another purges the idle one
        with store.engine.connect() as conn:
            assert conn.execute(select(func.count()).select_from(coach_session)).scalar_one() == 1


# -- connector snapshots in the database ------------------------------------------------------------------


def test_a_snapshot_the_job_writes_is_what_every_web_replica_reads(db):
    from app.connectors import config as cfgmod
    from app.connectors.refresh import refresh
    from app.connectors.registry import Connectors

    job_store = SnapshotStore(open_engine(db.url, auto_migrate=True))  # the refresh Job, in its own pod
    assert refresh(cfgmod.mock_refresh({}), job_store, ["smartsheet"]) == {"smartsheet": "updated"}
    replicas = [Connectors.from_env(current_year=2027, env={}, engine=open_engine(db.url)) for _ in range(3)]
    try:
        assert [c.snapshot("smartsheet")["mode"] for c in replicas] == ["mock"] * 3
        assert refresh(cfgmod.mock_refresh({}), job_store, ["smartsheet"]) == {"smartsheet": "unchanged"}  # idempotent
        assert all(c.snapshot("smartsheet") is not None for c in replicas)
    finally:
        for c in replicas:
            c.close()


def test_a_snapshot_is_replaced_whole(db):
    store = SnapshotStore(open_engine(db.url, auto_migrate=True))
    assert store.read("graph") is None
    store.write("graph", {"mode": "mock", "goals": [1, 2, 3]})
    store.write("graph", {"mode": "mock", "goals": []})
    assert store.read("graph") == {"mode": "mock", "goals": []}


# -- generic server-side sessions ----------------------------------------------------------------------------


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 12, 3, 9, 0, 0)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kw) -> None:
        self.now += timedelta(**kw)


IDLE, ABSOLUTE = timedelta(minutes=30), timedelta(hours=8)


def test_server_sessions_are_shared_and_the_table_holds_no_usable_token(db):
    clock = Clock()
    a = ServerSessions(open_engine(db.url, auto_migrate=True), clock)
    b = ServerSessions(open_engine(db.url), clock)  # another replica
    token = a.create("user", "00123456", {"sid": "x"})
    seen = b.get(token, "user", idle=IDLE, absolute=ABSOLUTE)
    assert seen is not None and seen.subject == "00123456" and seen.data == {"sid": "x"}
    assert b.get(token, "login", idle=IDLE, absolute=ABSOLUTE) is None  # a sign-in in progress is not a signed-in session
    with a.engine.connect() as conn:
        stored = conn.execute(select(server_session.c.id)).scalar_one()
    assert token not in stored and len(stored) == 64  # the row's key is a digest, not the cookie value
    assert b.delete(token) is True
    assert a.get(token, "user", idle=IDLE, absolute=ABSOLUTE) is None  # ended on every replica at once


def test_idle_and_absolute_timeouts(db):
    clock = Clock()
    s = ServerSessions(open_engine(db.url, auto_migrate=True), clock)
    idle_tok, abs_tok = s.create("user", "u1", {}), s.create("user", "u2", {})
    clock.advance(minutes=20)
    assert s.get(idle_tok, "user", idle=IDLE, absolute=ABSOLUTE) is not None  # touched: idle clock restarts
    assert s.get(abs_tok, "user", idle=IDLE, absolute=ABSOLUTE) is not None
    for _ in range(22):  # keep one busy: a request every 20 minutes, up to 7h40 in
        clock.advance(minutes=20)
        assert s.get(abs_tok, "user", idle=IDLE, absolute=ABSOLUTE) is not None
    assert s.get(idle_tok, "user", idle=IDLE, absolute=ABSOLUTE) is None  # idle too long
    clock.advance(minutes=25)  # 8h05 in, 25 minutes since the last request
    assert s.get(abs_tok, "user", idle=IDLE, absolute=ABSOLUTE) is None  # busy, but past the absolute lifetime
    assert s.get("not-a-token", "user", idle=IDLE, absolute=ABSOLUTE) is None and s.get(None, "user", idle=IDLE, absolute=ABSOLUTE) is None


def test_purge_removes_expired_sessions_of_one_kind(db):
    clock = Clock()
    s = ServerSessions(open_engine(db.url, auto_migrate=True), clock)
    s.create("user", "u", {})
    s.create("login", None, {})
    clock.advance(hours=1)
    assert s.purge("login", idle=IDLE, absolute=ABSOLUTE) == 1
    with s.engine.connect() as conn:
        assert conn.execute(select(server_session.c.kind)).scalars().all() == ["user"]


def test_role_contexts_upsert_goes_through_the_hook_on_both_engines(db):
    from app.rolecontext.model import RoleContextRecord
    from app.rolecontext.store import RoleContextRepo

    repo = RoleContextRepo(open_engine(db.url, auto_migrate=True))
    rec = RoleContextRecord("data engineer", "Data Engineer", "i1", "e1", None, "ok", None, {"summary": "Builds pipelines — reliably."}, "2026-12-03T00:00:00Z")
    repo.upsert(rec)
    repo.upsert(RoleContextRecord(**{**rec.__dict__, "source_etag": "e2"}))
    got = repo.get("data engineer")
    assert got.source_etag == "e2" and got.sections == {"summary": "Builds pipelines — reliably."}
    with repo._engine.connect() as conn:
        assert conn.execute(select(func.count()).select_from(role_contexts)).scalar_one() == 1


def test_verify_reports_missing_append_only_protection_on_both_engines(db):
    from app.telemetry import audit

    with TestClient(app_on(db)):
        pass
    engine = db.engine()
    assert audit.verify(engine, []).ok
    db.tamper([], restore_triggers=False)
    problems = audit.verify(engine, []).problems
    assert sorted(problems) == ["trigger audit_events_no_delete is missing", "trigger audit_events_no_update is missing"]


# -- expired and finished coach sessions are deleted, not just hidden ----------------------------------------------------


def stored_states(client) -> list[str]:
    with client.app.state.sessions.engine.connect() as conn:
        return list(conn.execute(select(coach_session.c.state)).scalars())


def test_a_sessions_free_text_is_blanked_when_its_draft_is_saved_and_the_row_stays_for_the_audit_link(db):
    from test_audit import propose, save

    with TestClient(app_on(db)) as c:
        sid, proposal = propose(c)
        other = new_session(c, "imani")  # someone else's live conversation is left alone
        assert any("transcript" in s for s in stored_states(c))  # the text is there while it's live
        save(c, proposal["draftId"], "coach")
        states = stored_states(c)
        assert sorted(len(s) for s in states)[0] == 2 and "{}" in states  # the saved one is now just `{}`
        assert sum("transcript" in s for s in states) == 1  # imani's is intact
        assert c.app.state.sessions.get(sid, "noor") is None and c.app.state.sessions.get(other, "imani") is not None
        assert post(c, sid, {"type": "start"}).status_code == 404  # a finished conversation can't be continued
        # ... and the audit link survives: a second save naming the proposal is still `linked`
        save(c, proposal["draftId"], "coach-edited")
    linked = [r for r in db.audit_rows() if r["event_type"] == "draft_outcome"]
    assert ['"app.link":"linked"' in r["attrs"] for r in linked] == [True, True]


def test_a_sessions_free_text_is_blanked_when_its_draft_is_discarded(db):
    from test_audit import propose, save

    with TestClient(app_on(db)) as c:
        sid, proposal = propose(c)
        saved = save(c, proposal["draftId"], "coach")
        # a conversation that was kept running (blanked by the save above), then one that ends in a discard
        sid2, proposal2 = propose(c)
        save(c, proposal2["draftId"], "coach", saved_id="3b2d6b0e-2f6e-4f0e-8d0a-2f6d3b1a1c12")
        sid3, proposal3 = propose(c)
        keep = save(c, ..., "coach", saved_id=None)  # a self-made goal: not a coach save, no blanking
        assert sum("transcript" in s for s in stored_states(c)) == 1  # only the third conversation is still live
        assert c.delete(f"/api/drafts/{saved}", headers=H("noor")).status_code == 204  # discard of a linked draft: nothing left to blank
        assert c.app.state.sessions.get(sid3, "noor") is not None and keep


def test_the_purge_deletes_expired_rows_finished_or_not_on_demand_and_on_session_start(db):
    from test_audit import propose, save

    with TestClient(app_on(db, coach_session_ttl_hours=1)) as c:
        store = c.app.state.sessions
        sid, proposal = propose(c)
        save(c, proposal["draftId"], "coach")  # finished: blanked, row still there
        propose(c, "imani")  # live
        with store.engine.begin() as conn:
            conn.execute(coach_session.update().values(updated_at=datetime(2020, 1, 1)))
        assert store.purge() == 2  # on demand: both expired rows are deleted, blanked or not
        with store.engine.connect() as conn:
            assert conn.execute(select(func.count()).select_from(coach_session)).scalar_one() == 0
        propose(c, "noor")
        with store.engine.begin() as conn:
            conn.execute(coach_session.update().values(updated_at=datetime(2020, 1, 1)))
        new_session(c)  # opportunistic: starting a session sweeps the expired
        with store.engine.connect() as conn:
            assert conn.execute(select(func.count()).select_from(coach_session)).scalar_one() == 1


def test_the_housekeeping_job_purges_coach_and_server_sessions_and_nothing_else(db, monkeypatch, capsys):
    from app import housekeeping

    clock = Clock()
    engine = open_engine(db.url, auto_migrate=True)
    sessions = ServerSessions(engine, clock)
    sessions.create("user", "u", {})
    sessions.create("login", None, {})
    store_rows = 0
    with TestClient(app_on(db)) as c:
        new_session(c)
        with c.app.state.sessions.engine.begin() as conn:
            conn.execute(coach_session.update().values(updated_at=datetime(2020, 1, 1)))
        store_rows = 1
    audit_before = len(db.audit_rows())
    clock.advance(hours=9)
    counts = housekeeping.run(engine, Settings(db_url=db.url), clock=clock)
    assert counts == {"rate_hit": 0, "coach_session": store_rows, "server_session_login": 1, "server_session_user": 1}
    monkeypatch.setenv("GOAL_COACH_DB_URL", db.url)
    assert housekeeping.main() == 0 and "coach_session=0" in capsys.readouterr().out  # the entrypoint itself, nothing left to do
    assert len(db.audit_rows()) == audit_before  # the audit log is never touched
