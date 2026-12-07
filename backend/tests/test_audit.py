"""The append-only audit event log (Langfuse plan, phase 4; EU AI Act Art 12). Models are mocked.

- Every row validates against allowlist.yaml; no user id; no content (the canary test in
  test_telemetry.py also dumps the table).
- UPDATE and DELETE are rejected by triggers, and nothing in the code writes either.
- `audit:verify` catches an edited row and a truncated tail (the second only through the anchor).
- Each conversation path writes its expected events.
- A turn's span and its audit row carry identical attributes (and so do the other events').
- session_started, draft_proposed and draft_outcome roll back with their state change.
- A pure event that can't be written fails open, loudly: `app.audit_write_failed`, a content-free line.
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import re
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

import httpx2
import pytest
from fastapi.testclient import TestClient
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from sqlalchemy import event
from sqlalchemy.exc import DBAPIError

from app import audit_cli, telemetry
from app.settings import Settings
from app.telemetry import allowlist, audit
from app.web import create_app

from conftest import H
from test_api import goal
from test_telemetry import DRAFT, FOLLOW, Model, live_app, model_out, new_session, post

ALLOW = allowlist.load()
SCRIPTED = [
    {"type": "start"},
    {"type": "choose", "optionId": "run"},
    {"type": "chooseMany", "optionIds": ["reliability", "dq-checks", "incidents"]},
    {"type": "choose", "optionId": "technical"},
    {"type": "choose", "optionId": "dq"},
    {"type": "choose", "optionId": "incident-reports"},  # the draft
]
ANCHOR = re.compile(r"audit anchor head=[0-9a-f]{64} rows=\d+")


def session_count(c) -> int:
    from sqlalchemy import func, select

    from app.db import coach_session

    with c.app.state.sessions.engine.connect() as conn:
        return conn.execute(select(func.count()).select_from(coach_session)).scalar_one()


def make_app(db):
    return create_app(Settings(db_url=db.url, dist_dir=None, scripted_delay=False))


def rows(db) -> list[dict]:
    return db.audit_rows()


def types(db) -> list[str]:
    return [r["event_type"] for r in rows(db)]


def normal(attrs) -> dict:
    return json.loads(audit.canonical(dict(attrs)))  # tuples (a span's string list) become lists, as in the row


def scripted_session(c, events=SCRIPTED, pid="noor") -> str:
    sid = new_session(c, pid)
    for e in events:
        assert post(c, sid, e, pid).status_code == 200
    return sid


def anchors(caplog) -> list[str]:
    records = [*caplog.get_records("setup"), *caplog.records]  # the fixture logged in its setup phase
    return [r.getMessage() for r in records if r.name == "goal_coach.audit" and ANCHOR.search(r.getMessage())]


@pytest.fixture
def audited(db, caplog):
    """An app with a scripted conversation, a saved, an edited and a discarded draft, and the anchor lines."""
    caplog.set_level(logging.INFO)
    with TestClient(make_app(db)) as c:
        scripted_session(c)
        a, b, d = (str(uuid.uuid4()) for _ in range(3))
        for did, source, pos in ((a, "coach", 0), (b, "coach-edited", 1), (d, "self", 2)):
            assert c.put(f"/api/drafts/{did}", json=goal(source=source, position=pos), headers=H("noor")).status_code == 200
        assert c.delete(f"/api/drafts/{d}", headers=H("noor")).status_code == 204
        audit.anchor()  # what the daily anchor does: the head hash and row count, to the platform log
    return db


# -- what a row is ---------------------------------------------------------------------------------


def test_every_row_validates_against_the_allow_list_and_has_no_user_id(audited):
    table = rows(audited)
    assert {r["event_type"] for r in table} == {"app_started", "session_started", "turn_completed", "draft_proposed", "draft_outcome"}
    for r in table:
        assert ALLOW.span_violation(ALLOW.audit_events[r["event_type"]], json.loads(r["attrs"])) is None, r["event_type"]
        assert r["session_id"] is None or re.fullmatch(r"[0-9a-f]{32}", r["session_id"])
        assert re.fullmatch(r"[0-9a-f]{64}", r["prompt_version"]) and r["app_version"] == telemetry.SERVICE_VERSION
        assert r["ts"].endswith("Z") and set(r) == {"id", "ts", "event_type", "session_id", "attrs", "prompt_version", "app_version", "prev_hash", "hash"}
    dump = json.dumps(table)
    assert not re.search(r"noor|user_id|person_ref|sf_user|X-Demo", dump, re.I)  # the demo person's id, name, anything like a user id
    assert [d["event_type"] for d in table if d["event_type"] == "draft_outcome"] and {json.loads(r["attrs"])["app.draft_outcome"] for r in table if r["event_type"] == "draft_outcome"} == {"accepted", "edited", "saved", "discarded"}
    assert audit.verify(audited.engine(), []).ok


def test_the_event_lists_in_the_allow_list_and_the_code_agree():
    assert set(ALLOW.audit_events) == {
        "app_started", "session_started", "turn_completed", "model_call", "draft_proposed", "draft_outcome",
        "out_of_scope_declined", "refusal", "handover_to_scripted", "turn_failed", "sf_token_exchange", "coach_mode_changed",
    }  # fmt: skip
    assert audit.TRANSACTIONAL == {"session_started", "draft_proposed", "draft_outcome", "coach_mode_changed"}
    with pytest.raises(audit.AuditError):
        audit.emit("not_an_event", {})
    for name in ALLOW.audit_events.values():  # no span that carries an audit event may allow content-like free text
        assert "app.audit_write_failed" in ALLOW.spans[name]


def test_update_and_delete_are_rejected_and_the_code_has_no_such_path(audited):
    engine = audited.engine()
    before = rows(audited)
    for statement in ("UPDATE audit_events SET event_type = 'x'", "UPDATE audit_events SET attrs = '{}' WHERE id = 1", "DELETE FROM audit_events", "DELETE FROM audit_events WHERE id = 1"):
        with pytest.raises(DBAPIError, match="append-only"):
            with engine.begin() as conn:  # one transaction each: on Azure SQL a trigger's error dooms the whole transaction
                conn.exec_driver_sql(statement)
    assert rows(audited) == before
    source = "\n".join(p.read_text() for p in Path(audit.__file__).parents[1].rglob("*.py"))
    assert not re.search(r"(update|delete)\(\s*(db\.)?audit_events", source)
    assert not re.search(r"(UPDATE|DELETE\s+FROM)\s+audit_events", source, re.I)


# -- verify ----------------------------------------------------------------------------------------


def run_cli(monkeypatch, db, *argv) -> tuple[int, str]:
    monkeypatch.setenv("GOAL_COACH_DB_URL", db.url)
    out = io.StringIO()
    return audit_cli.main(list(argv), out), out.getvalue()


def tamper(db, *statements, restore_triggers=True) -> None:
    """What someone with database access does: drop the triggers, change the rows, and (a careful one) put the triggers back."""
    db.tamper(statements, restore_triggers)


def test_verify_passes_a_clean_chain_against_the_anchor(audited, caplog, monkeypatch, tmp_path):
    log = tmp_path / "platform.log"
    log.write_text("\n".join(anchors(caplog)))
    code, out = run_cli(monkeypatch, audited, "verify", "--anchor", str(log))
    n = len(rows(audited))
    assert code == 0 and out.startswith(f"audit chain: OK rows={n} head={rows(audited)[-1]['hash']} anchors_checked=")
    print(out)


def test_verify_without_an_anchor_says_a_truncation_cannot_be_seen(audited, monkeypatch):
    code, out = run_cli(monkeypatch, audited, "verify")
    assert code == 2 and "intact" in out and "NOT ANCHORED" in out
    tamper(audited, "DELETE FROM audit_events WHERE id > 3")  # a cut-off tail leaves a valid chain
    code, out = run_cli(monkeypatch, audited, "verify")
    assert code == 2 and "intact rows=3" in out


def test_verify_catches_an_edited_row(audited, caplog, monkeypatch, tmp_path):
    log = tmp_path / "platform.log"
    log.write_text("\n".join(anchors(caplog)))
    tamper(audited, """UPDATE audit_events SET attrs = '{"app.mode":"reflect","app.coach":"live"}' WHERE id = 2""")
    code, out = run_cli(monkeypatch, audited, "verify", "--anchor", str(log))
    assert code == 1 and "FAILED" in out and "row 2: hash does not match the row's contents (edited)" in out
    print(out)


def test_verify_catches_a_truncated_tail_through_the_anchor(audited, caplog, monkeypatch, tmp_path):
    log = tmp_path / "platform.log"
    log.write_text("\n".join(anchors(caplog)))
    total = len(rows(audited))
    tamper(audited, f"DELETE FROM audit_events WHERE id > {total - 2}")
    code, out = run_cli(monkeypatch, audited, "verify", "--anchor", str(log))
    assert code == 1 and f"truncated: an anchor names {total} rows, the table has {total - 2}" in out
    print(out)


def test_verify_catches_the_last_row_edited_with_its_hash_recomputed(audited, caplog, monkeypatch, tmp_path):
    """An editor who recomputes the head row's hash keeps the chain valid; only the anchor sees it."""
    log = tmp_path / "platform.log"
    log.write_text("\n".join(anchors(caplog)))
    last = rows(audited)[-1]
    attrs = '{"app.draft_id":"00000000000000000000000000000000","app.draft_outcome":"saved","app.draft_source":"self"}'
    new = audit.compute_hash(last["id"], last["ts"], last["event_type"], last["session_id"], attrs, last["prompt_version"], last["app_version"], last["prev_hash"])
    tamper(audited, f"UPDATE audit_events SET attrs = '{attrs}', hash = '{new}' WHERE id = {last['id']}")
    assert run_cli(monkeypatch, audited, "verify")[0] == 2  # alone, the chain looks fine
    code, out = run_cli(monkeypatch, audited, "verify", "--anchor", str(log))
    assert code == 1 and f"row {last['id']} does not match the anchor's head hash" in out


def test_verify_catches_a_removed_middle_row_and_missing_triggers(audited, monkeypatch):
    tamper(audited, "DELETE FROM audit_events WHERE id = 3", restore_triggers=False)
    code, out = run_cli(monkeypatch, audited, "verify")
    assert code == 1 and "expected id 3, found 4" in out and "prev_hash" in out and "trigger audit_events_no_update is missing" in out


def test_export_is_jsonl_and_bounded_by_time(audited, monkeypatch):
    table = rows(audited)
    code, out = run_cli(monkeypatch, audited, "export", "--from", "2000-01-01T00:00:00Z", "--to", "2100-01-01T00:00:00Z")
    lines = [json.loads(line) for line in out.splitlines()]
    assert code == 0 and [r["id"] for r in lines] == [r["id"] for r in table]
    assert lines[0]["attrs"] == json.loads(table[0]["attrs"]) and isinstance(lines[0]["attrs"], dict)
    code, out = run_cli(monkeypatch, audited, "export", "--from", table[2]["ts"], "--to", table[3]["ts"])
    assert [json.loads(line)["id"] for line in out.splitlines()] == [3, 4]
    assert run_cli(monkeypatch, audited, "export", "--from", "2100-01-01", "--to", "2101-01-01")[1] == ""


# -- the anchor ------------------------------------------------------------------------------------


def test_the_anchor_is_metadata_only_on_start_and_daily(db, caplog, monkeypatch):
    caplog.set_level(logging.INFO)
    with TestClient(make_app(db)):
        at_start = anchors(caplog)
        assert len(at_start) == 1 and at_start[0].endswith("rows=1")
        monkeypatch.setattr(audit, "ANCHOR_INTERVAL_S", 0.01)

        async def wait():
            task = asyncio.create_task(audit.anchor_daily())
            await asyncio.sleep(0.1)
            task.cancel()

        asyncio.run(wait())
        assert len(anchors(caplog)) >= 3  # the daily loop logs again
    head = rows(db)[0]["hash"]
    assert at_start[0] == f"audit anchor head={head} rows=1"  # nothing but the head hash and the count


def test_retention_is_a_setting_with_a_six_month_floor_and_no_deletion_job(monkeypatch):
    assert Settings().audit_retention_months == 6
    monkeypatch.setenv("AUDIT_RETENTION_MONTHS", "96")
    assert Settings().audit_retention_months == 96
    monkeypatch.setenv("AUDIT_RETENTION_MONTHS", "5")
    with pytest.raises(ValueError, match="at least 6"):
        Settings()


# -- each conversation path writes its events ------------------------------------------------------


def test_scripted_goal_path_writes_its_events(db):
    with TestClient(make_app(db)) as c:
        sid = scripted_session(c)
        assert post(c, sid, {"type": "regenerate"}).status_code == 200  # another draft
        assert post(c, sid, {"type": "text", "text": "x" * 1}).status_code == 200
    got = types(db)
    assert got[:2] == ["app_started", "session_started"]
    assert got.count("turn_completed") == len(SCRIPTED) + 2
    assert got.count("draft_proposed") == 2 and got.count("model_call") == 0
    table = rows(db)
    started = json.loads(table[1]["attrs"])
    assert started == {"app.mode": "goal", "app.coach": "scripted"}
    assert json.loads(table[0]["attrs"])["app.git_sha"] and table[0]["session_id"] is None
    # the draft is proposed in the same turn that proposed it, with one id per proposal and nothing else
    ids = [json.loads(r["attrs"])["app.draft_id"] for r in table if r["event_type"] == "draft_proposed"]
    assert len(set(ids)) == 2 and all(set(json.loads(r["attrs"])) == {"app.draft_id"} for r in table if r["event_type"] == "draft_proposed")
    assert {r["session_id"] for r in table if r["event_type"] != "app_started"} == {table[1]["session_id"]}


def test_reflection_path_writes_session_and_turn_events(db):
    with TestClient(make_app(db)) as c:
        s = c.post("/api/coach/sessions", headers=H("noor"), json={"reflectOn": "G4-1018"}).json()["session"]
        assert post(c, s["id"], {"type": "start"}).status_code == 200
    table = [r for r in rows(db) if r["event_type"] != "sf_token_exchange"]  # reading the goal exchanged a token: its own event
    assert json.loads(table[1]["attrs"]) == {"app.mode": "reflect", "app.coach": "scripted"}
    assert [r["event_type"] for r in table] == ["app_started", "session_started", "turn_completed"]
    assert json.loads(table[2]["attrs"])["app.mode"] == "reflect"


def test_live_paths_write_model_calls_and_the_special_events(db, monkeypatch):
    model = Model()
    with TestClient(live_app(db, monkeypatch, model, exporter="none")) as c:
        from test_live_coach import reply

        model.replies += [
            reply(model_out()),  # start
            reply(model_out(kind="out_of_scope", scope="rating_or_evaluation")),  # declined
            reply(model_out(), stop_reason="refusal", stop_details={"type": "refusal", "category": "cyber", "explanation": "x"}),  # refusal
            httpx2.ConnectError("down"),  # the second failure in a row: handed over
            reply(model_out()),  # a new session: a draft
            reply(model_out(kind="draft", step="draft", question="Adjust?", labels=FOLLOW, draft=DRAFT)),
        ]
        sid = new_session(c)
        for e in [{"type": "start"}, {"type": "text", "text": "Rate my manager"}, {"type": "choose", "optionId": "o1"}, {"type": "choose", "optionId": "o1"}]:
            assert post(c, sid, e).status_code == 200
        sid = new_session(c)
        for e in [{"type": "start"}, {"type": "choose", "optionId": "o1"}]:
            assert post(c, sid, e).status_code == 200
    table = rows(db)
    got = [r["event_type"] for r in table]
    assert got.count("model_call") == 6 and got.count("turn_completed") == 6
    assert got.count("session_started") == 2
    assert got.count("out_of_scope_declined") == 1 and got.count("refusal") == 1 and got.count("handover_to_scripted") == 1
    assert got.count("draft_proposed") == 1
    by = {t: [json.loads(r["attrs"]) for r in table if r["event_type"] == t] for t in set(got)}
    assert by["out_of_scope_declined"][0]["app.scope_category"] == "rating_or_evaluation"
    assert by["refusal"][0] == {"app.step": "workType", "app.fallback_reason": "refusal"}
    assert by["handover_to_scripted"][0]["app.fallback_reason"] == "connection"
    chats = by["model_call"]
    assert chats[0]["gen_ai.usage.input_tokens"] == 100 and chats[0]["gen_ai.response.finish_reasons"] == ["end_turn"]
    assert chats[2]["gen_ai.response.finish_reasons"] == ["refusal"] and chats[3]["error.type"] == "APIConnectionError"
    assert all("app.duration_ms" in c and c["app.session_id"] for c in chats)
    sessions = {r["session_id"] for r in table if r["event_type"] == "model_call"}
    assert sessions == {r["session_id"] for r in table if r["event_type"] == "session_started"}  # a model call carries its session


def test_draft_outcomes_are_written_with_the_save_and_the_discard(db):
    with TestClient(make_app(db)) as c:
        a = str(uuid.uuid4())
        assert c.put(f"/api/drafts/{a}", json=goal(source="coach"), headers=H("noor")).status_code == 200
        assert c.put(f"/api/drafts/{a}", json=goal(source="coach-edited"), headers=H("noor")).status_code == 200
        assert c.delete(f"/api/drafts/{uuid.uuid4()}", headers=H("noor")).status_code == 204  # nothing there: nothing logged
        assert c.delete(f"/api/drafts/{a}", headers=H("noor")).status_code == 204
        assert c.put(f"/api/drafts/{a}", json=goal(description=""), headers=H("noor")).status_code == 422  # refused: nothing logged
    outcomes = [json.loads(r["attrs"]) for r in rows(db) if r["event_type"] == "draft_outcome"]
    assert [(o["app.draft_outcome"], o["app.draft_source"]) for o in outcomes] == [("accepted", "coach"), ("edited", "coach-edited"), ("discarded", "coach-edited")]
    assert {o["app.saved_draft_id"] for o in outcomes} == {a.replace("-", "")}  # the saved goal's own id
    assert all("app.draft_id" not in o and "app.link" not in o for o in outcomes)  # no proposal id was sent: no link


# -- one dict, two stores --------------------------------------------------------------------------


def test_a_turns_span_and_audit_row_carry_identical_attributes(db, monkeypatch):
    from test_live_coach import reply

    monkeypatch.setenv("TELEMETRY_EXPORTER", "console")
    model = Model()
    spans = InMemorySpanExporter()
    with TestClient(live_app(db, monkeypatch, model, exporter="console")) as c:
        telemetry.attach_exporter(spans)
        model.replies += [reply(model_out()), reply(model_out(kind="out_of_scope", scope="pay")), reply(model_out(), stop_reason="refusal"), httpx2.ConnectError("c"), reply(model_out(kind="draft", step="draft", question="Adjust?", labels=FOLLOW, draft=DRAFT))]
        sid = new_session(c)
        for e in [{"type": "start"}, {"type": "text", "text": "pay?"}, {"type": "choose", "optionId": "o1"}, {"type": "choose", "optionId": "o1"}]:
            assert post(c, sid, e).status_code == 200
        new = new_session(c)
        assert post(c, new, {"type": "start"}).status_code == 200
        assert c.put(f"/api/drafts/{uuid.uuid4()}", json=goal(source="coach"), headers=H("noor")).status_code == 200
        assert post(c, "0" * 32, {"type": "start"}).status_code == 404  # turn_failed
    table = rows(db)
    finished = spans.get_finished_spans()
    audited_spans = set(ALLOW.audit_events.values())
    for event_type, name in ALLOW.audit_events.items():
        if event_type in ("app_started", "sf_token_exchange", "coach_mode_changed"):
            continue  # app_started: before the test's exporter was attached. sf_token_exchange: tests/test_sf_token_provider.py. coach_mode_changed: tests/test_killswitch.py
        from_spans = sorted(audit.canonical(normal(s.attributes)) for s in finished if s.name == name)
        from_rows = sorted(audit.canonical(json.loads(r["attrs"])) for r in table if r["event_type"] == event_type)
        assert from_spans == from_rows and from_rows, event_type  # a turn's span and its row: the same dict, event by event
    assert {s.name for s in finished} <= audited_spans | {"audit.app_started"}
    turn_row = next(r for r in table if r["event_type"] == "turn_completed")
    turn_span = next(s for s in finished if s.name == "coach.turn")
    assert normal(turn_span.attributes) == json.loads(turn_row["attrs"]) and turn_row["session_id"] == turn_span.attributes["app.session_id"]
    assert "app.audit_write_failed" not in json.dumps([json.loads(r["attrs"]) for r in table])


# -- transactional events roll back with their state change ----------------------------------------


def test_a_draft_save_and_its_audit_row_commit_or_roll_back_together(db, monkeypatch):
    real = audit.emit
    with TestClient(make_app(db)) as c:
        a = str(uuid.uuid4())
        n = len(rows(db))

        def row_fails(event_type, attrs, **kw):
            if event_type == "draft_outcome":
                raise audit.AuditError("no row")
            return real(event_type, attrs, **kw)

        monkeypatch.setattr(audit, "emit", row_fails)
        assert c.put(f"/api/drafts/{a}", json=goal(), headers=H("noor")).status_code == 500
        assert c.get("/api/drafts", headers=H("noor")).json() == {"drafts": []}  # no row, no save

        def state_fails_after_the_row(event_type, attrs, **kw):
            real(event_type, attrs, **kw)  # the row is in the open transaction now
            if event_type == "draft_outcome":
                raise RuntimeError("the save fails after the row was written")

        monkeypatch.setattr(audit, "emit", state_fails_after_the_row)
        assert c.put(f"/api/drafts/{a}", json=goal(), headers=H("noor")).status_code == 500
        assert c.get("/api/drafts", headers=H("noor")).json() == {"drafts": []}
        assert len(rows(db)) == n  # the row rolled back with the save
        monkeypatch.setattr(audit, "emit", real)
        assert c.put(f"/api/drafts/{a}", json=goal(), headers=H("noor")).status_code == 200
        monkeypatch.setattr(audit, "emit", row_fails)
        assert c.delete(f"/api/drafts/{a}", headers=H("noor")).status_code == 500
        assert len(c.get("/api/drafts", headers=H("noor")).json()["drafts"]) == 1  # not deleted without its row
    assert types(db).count("draft_outcome") == 1


def test_a_session_and_a_proposal_exist_only_with_their_rows(db, monkeypatch):
    real = audit.emit
    with TestClient(make_app(db)) as c:
        monkeypatch.setattr(audit, "emit", lambda t, a, **kw: (_ for _ in ()).throw(audit.AuditError("x")) if t == "session_started" else real(t, a, **kw))
        assert c.post("/api/coach/sessions", headers=H("noor")).status_code == 500
        assert session_count(c) == 0  # no unlogged session
        monkeypatch.setattr(audit, "emit", real)
        sid = scripted_session(c, SCRIPTED[:-1])
        n = len(rows(db))
        monkeypatch.setattr(audit, "emit", lambda t, a, **kw: (_ for _ in ()).throw(audit.AuditError("x")) if t == "draft_proposed" else real(t, a, **kw))
        assert post(c, sid, SCRIPTED[-1]).status_code == 500  # the proposing turn doesn't happen
        assert c.app.state.sessions.get(sid, "noor").session.proposal is None
        monkeypatch.setattr(audit, "emit", real)
        assert post(c, sid, SCRIPTED[-1]).status_code == 200  # and can be retried from the same place
        assert c.app.state.sessions.get(sid, "noor").session.proposal is not None
    # the refused proposing turn left a turn_failed row, the retry its draft_proposed (in the turn) and turn_completed (when the span ends)
    assert types(db).count("draft_proposed") == 1 and types(db)[n:] == ["turn_failed", "draft_proposed", "turn_completed"]


# -- pure events fail open, loudly -----------------------------------------------------------------

C_FAIL = "CANARYauditfailure8d2e"


def test_a_failed_pure_event_marks_the_span_logs_content_free_and_never_blocks_the_turn(db, monkeypatch, caplog, capfd):
    monkeypatch.setenv("TELEMETRY_EXPORTER", "console")
    caplog.set_level(logging.DEBUG)
    spans = InMemorySpanExporter()
    real = audit._append

    def broken(conn, event_type, attrs, session_id):
        if event_type != "session_started":
            raise RuntimeError(f"disk on fire {C_FAIL}")
        return real(conn, event_type, attrs, session_id)

    with TestClient(make_app(db)) as c:
        telemetry.attach_exporter(spans)
        monkeypatch.setattr(audit, "_append", broken)
        sid = new_session(c)
        assert post(c, sid, {"type": "start"}).status_code == 200  # the coaching turn goes on
        assert post(c, sid, {"type": "choose", "optionId": "run"}).status_code == 200
    turns = [s for s in spans.get_finished_spans() if s.name == "coach.turn"]
    assert len(turns) == 2 and all(s.attributes["app.audit_write_failed"] is True for s in turns)  # the span says so
    assert "app.audit_write_failed" not in json.dumps([json.loads(r["attrs"]) for r in rows(db)])
    assert types(db) == ["app_started", "session_started"]  # no turn rows were written
    lines = [r.getMessage() for r in caplog.records if r.name == "goal_coach.audit" and r.levelno == logging.ERROR]
    assert lines == ["audit write failed: event=turn_completed error=RuntimeError"] * 2  # the class name, never the message
    assert C_FAIL not in caplog.text and C_FAIL not in capfd.readouterr().out
    assert ALLOW.span_violation("coach.turn", dict(turns[0].attributes)) is None


def test_a_failed_model_call_row_and_a_failed_special_event_are_flagged_on_their_spans(db, monkeypatch, caplog):
    from test_live_coach import reply

    caplog.set_level(logging.INFO)
    model = Model()
    spans = InMemorySpanExporter()
    with TestClient(live_app(db, monkeypatch, model, exporter="console")) as c:
        telemetry.attach_exporter(spans)
        model.replies += [reply(model_out()), reply(model_out(kind="out_of_scope", scope="pay"))]
        sid = new_session(c)
        monkeypatch.setattr(audit, "_append", lambda *a, **k: (_ for _ in ()).throw(OSError(C_FAIL)))
        for e in [{"type": "start"}, {"type": "text", "text": "pay?"}]:
            assert post(c, sid, e).status_code == 200
    by = {s.name: s for s in spans.get_finished_spans()}
    assert all(s.attributes["app.audit_write_failed"] is True for s in spans.get_finished_spans() if s.name in ("gen_ai.chat", "coach.turn"))
    assert by["audit.out_of_scope_declined"].attributes["app.audit_write_failed"] is True
    assert C_FAIL not in caplog.text
    errors = sorted(r.getMessage() for r in caplog.records if r.levelno == logging.ERROR and r.name == "goal_coach.audit")
    assert errors == [
        "audit write failed: event=model_call error=OSError",
        "audit write failed: event=model_call error=OSError",
        "audit write failed: event=out_of_scope_declined error=OSError",
        "audit write failed: event=turn_completed error=OSError",
        "audit write failed: event=turn_completed error=OSError",
    ]


def test_an_attribute_that_breaks_the_allow_list_is_never_written(db, caplog):
    with TestClient(make_app(db)):
        audit.emit("refusal", {"app.step": "not a step, but a sentence of goal text"})
        audit.emit("refusal", {"app.step": "draft", "app.goal_text": "x"})
    assert types(db) == ["app_started"]
    assert [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR] == ["audit write failed: event=refusal error=AuditError"] * 2


def test_the_audit_log_works_with_telemetry_off(db):
    assert not telemetry.enabled()
    with TestClient(make_app(db)) as c:
        scripted_session(c, SCRIPTED[:2])
        assert not telemetry.enabled()
    assert types(db) == ["app_started", "session_started", "turn_completed", "turn_completed"]


# -- concurrent appends ----------------------------------------------------------------------------

N = 20


def run_together(fn, n=N) -> list[str]:
    """Runs fn(i) on n threads released at once; returns the exception class names raised."""
    start, errors = threading.Barrier(n), []

    def go(i):
        start.wait()
        try:
            fn(i)
        except Exception as e:  # noqa: BLE001
            errors.append(type(e).__name__)

    with ThreadPoolExecutor(n) as pool:
        list(pool.map(go, range(n)))
    return errors


def test_concurrent_transactional_appends_all_land_and_the_chain_verifies(db):
    def propose(_):
        with audit.transaction() as conn:
            audit.emit("draft_proposed", {"app.draft_id": uuid.uuid4().hex}, conn=conn, session_id=uuid.uuid4().hex)

    with TestClient(make_app(db)):
        assert run_together(propose) == []
    assert types(db) == ["app_started"] + ["draft_proposed"] * N
    assert audit.verify(db.engine(), []).ok


def test_concurrent_requests_get_no_500_and_every_state_change_has_its_row(db):
    statuses = []
    with TestClient(make_app(db)) as c:
        personas = ["noor", "imani", "ken", "leandro"]

        def sessions(i):
            statuses.append(c.post("/api/coach/sessions", headers=H(personas[i % 4])).status_code)

        def saves(i):
            statuses.append(c.put(f"/api/drafts/{uuid.uuid4()}", json=goal(source="coach", position=i // 4), headers=H(personas[i % 4])).status_code)

        assert run_together(sessions) == [] and run_together(saves) == []
        assert statuses == [201] * N + [200] * N
    got = types(db)
    assert got.count("session_started") == N and got.count("draft_outcome") == N and len(got) == 1 + 2 * N
    assert audit.verify(db.engine(), []).ok


# -- turn_failed -----------------------------------------------------------------------------------

C_BOOM = "CANARYturnfailed3c9a"


class Racing:
    """A coach whose turn changes the session, as another tab or a reset would while it 'thinks'."""

    def __init__(self, app, sid, how):
        self.app, self.sid, self.how = app, sid, how

    async def respond(self, session, event, make_id):
        store = self.app.state.sessions
        if self.how == "reset":
            store.clear()
        else:
            other = store.get(self.sid, "noor")  # another tab's request, written back first
            assert store.save(other, replace(other.session, step="focus")) == "saved"
        return replace(session, step="draft")


def failed_rows(db) -> list[dict]:
    return [{**r, "attrs": json.loads(r["attrs"])} for r in rows(db) if r["event_type"] == "turn_failed"]


def test_turn_failed_is_written_for_404_409_and_unhandled_errors_with_no_content(db, caplog):
    with TestClient(make_app(db)) as c:
        assert post(c, "0" * 32, {"type": "start"}).status_code == 404  # no such session
        real = c.app.state.make_coach
        for how, status in (("reset", 404), ("other-tab", 409)):
            sid = new_session(c)
            c.app.state.make_coach = lambda pace, sid=sid, how=how: Racing(c.app, sid, how)
            assert post(c, sid, {"type": "start"}).status_code == status

        class Exploding:
            async def respond(self, session, event, make_id):
                raise RuntimeError(f"boom {C_BOOM}")

        c.app.state.make_coach = lambda pace: Exploding()
        sid = new_session(c)
        assert post(c, sid, {"type": "start"}).status_code == 500
        c.app.state.make_coach = real
        assert post(c, sid, {"type": "start"}).status_code == 200  # a failed turn doesn't end the session
    failed = failed_rows(db)
    assert [f["attrs"] for f in failed] == [
        {"app.status_class": "4xx", "error.type": "HTTPException"},
        {"app.status_class": "4xx", "error.type": "HTTPException"},
        {"app.status_class": "4xx", "error.type": "HTTPException"},
        {"app.status_class": "5xx", "error.type": "RuntimeError"},
    ]
    assert failed[0]["session_id"] is None and all(f["session_id"] for f in failed[1:])  # an unknown session has no id to give
    assert failed[3]["session_id"] == [r for r in rows(db) if r["event_type"] == "session_started"][-1]["session_id"]
    assert C_BOOM not in json.dumps(rows(db)) and C_BOOM not in caplog.text
    # a failed turn is not a completed one
    assert types(db).count("turn_completed") == 1
    assert audit.verify(db.engine(), []).ok


def test_turn_failed_fails_open_the_error_is_still_what_the_person_gets(db, monkeypatch, caplog):
    with TestClient(make_app(db)) as c:
        monkeypatch.setattr(audit, "_append", lambda *a, **k: (_ for _ in ()).throw(OSError(C_BOOM)))
        assert post(c, "0" * 32, {"type": "start"}).status_code == 404
    assert [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR and r.name == "goal_coach.audit"] == ["audit write failed: event=turn_failed error=OSError"]
    assert C_BOOM not in caplog.text and failed_rows(db) == []


# -- demo reset ------------------------------------------------------------------------------------


def reset_app(db, monkeypatch, environment, flag):
    monkeypatch.setenv("TELEMETRY_ENVIRONMENT", environment)
    if flag is None:
        monkeypatch.delenv("DEMO_RESET_ENABLED", raising=False)  # the conftest turns it on for the other tests
    else:
        monkeypatch.setenv("DEMO_RESET_ENABLED", flag)
    return make_app(db)


@pytest.mark.parametrize(
    "environment, flag, status",
    [
        ("local", None, 404),  # the default is off, even in the default environment
        ("test", None, 404),
        ("production", None, 404),
        ("local", "1", 204),  # the flag turns it on...
        ("production", "1", 204),  # ...whatever the environment says
        ("local", "0", 404),
        ("local", "true", 404),  # only exactly 1 turns it on: anything else, an invalid value included, is off
        ("local", "maybe", 404),
        ("local", "", 404),
    ],
)
def test_demo_reset_fails_closed_and_never_touches_the_audit_log(db, monkeypatch, environment, flag, status):
    with TestClient(reset_app(db, monkeypatch, environment, flag)) as c:
        assert c.put(f"/api/drafts/{uuid.uuid4()}", json=goal(), headers=H("noor")).status_code == 200
        n = len(rows(db))
        assert c.post("/api/demo/reset", headers=H("noor")).status_code == status
        assert len(c.get("/api/drafts", headers=H("noor")).json()["drafts"]) == (0 if status == 204 else 1)
        assert c.post("/api/demo/reset").status_code == 401  # the identity header is still required
    assert len(rows(db)) == n and audit.verify(db.engine(), []).ok


def test_an_unset_flag_is_off_and_the_test_conftest_turns_it_on(monkeypatch):
    assert Settings().demo_reset_enabled  # conftest: DEMO_RESET_ENABLED=1
    monkeypatch.delenv("DEMO_RESET_ENABLED")
    assert not Settings().demo_reset_enabled


# -- a saved goal names the coach proposal it came from (Art 14) -----------------------------------

HEX32 = re.compile(r"[0-9a-f]{32}")


def propose(c, pid="noor", events=SCRIPTED) -> tuple[str, dict]:
    """A scripted conversation to the draft step: (the session's api id, the response's proposal)."""
    sid = new_session(c, pid)
    r = None
    for e in events:
        r = post(c, sid, e, pid)
        assert r.status_code == 200
    return sid, r.json()["session"]["proposal"]


def save(c, draft_id, source="coach", pid="noor", saved_id=None, **extra) -> str:
    saved_id = saved_id or str(uuid.uuid4())
    body = goal(source=source, **extra)
    if draft_id is not ...:
        body["draftId"] = draft_id
    assert c.put(f"/api/drafts/{saved_id}", json=body, headers=H(pid)).status_code == 200  # a save is never refused over the id
    return saved_id


def outcomes_of(db) -> list[dict]:
    return [{**r, "attrs": json.loads(r["attrs"])} for r in rows(db) if r["event_type"] == "draft_outcome"]


def test_the_proposal_response_carries_a_server_minted_id_the_row_carries_too(db):
    with TestClient(make_app(db)) as c:
        sid, first = propose(c)
        again = post(c, sid, {"type": "regenerate"}).json()["session"]["proposal"]
        earlier = post(c, sid, {"type": "text", "text": "keep going"})  # a turn that keeps the draft on screen, if any
        assert earlier.status_code == 200
    ids = [r for r in rows(db) if r["event_type"] == "draft_proposed"]
    assert HEX32.fullmatch(first["draftId"]) and first["draftId"] != again["draftId"]  # one id per proposal
    assert [json.loads(r["attrs"])["app.draft_id"] for r in ids][:2] == [first["draftId"], again["draftId"]]
    assert {r["session_id"] for r in ids} == {rows(db)[1]["session_id"]}  # and the proposing session


def test_a_session_that_has_no_proposal_has_no_draft_id_field(db):
    with TestClient(make_app(db)) as c:
        sid = new_session(c)
        assert "draftId" not in str(post(c, sid, {"type": "start"}).json())


def test_propose_then_accept_links_and_the_export_shows_the_joined_pair(db, monkeypatch):
    with TestClient(make_app(db)) as c:
        _, proposal = propose(c)
        saved = save(c, proposal["draftId"], "coach")
    (outcome,) = outcomes_of(db)
    assert outcome["attrs"] == {"app.saved_draft_id": saved.replace("-", ""), "app.draft_id": proposal["draftId"], "app.link": "linked", "app.draft_outcome": "accepted", "app.draft_source": "coach"}
    proposed = next(r for r in rows(db) if r["event_type"] == "draft_proposed")
    assert outcome["session_id"] == proposed["session_id"] and outcome["session_id"]  # the proposing session
    # audit:export joins them on app.draft_id and session_id
    code, text = run_cli(monkeypatch, db, "export", "--from", "2000-01-01", "--to", "2100-01-01")
    lines = [json.loads(line) for line in text.splitlines()]
    pair = [r for r in lines if r["attrs"].get("app.draft_id") == proposal["draftId"]]
    assert code == 0 and [r["event_type"] for r in pair] == ["draft_proposed", "draft_outcome"] and len({r["session_id"] for r in pair}) == 1
    print(json.dumps(pair, sort_keys=True, indent=1))


def test_propose_edit_save_links_as_edited_and_a_later_save_or_discard_keeps_the_link(db):
    with TestClient(make_app(db)) as c:
        _, proposal = propose(c)
        saved = save(c, proposal["draftId"], "coach-edited")
        save(c, ..., "coach-edited", saved_id=saved, description="Reworded again")  # a re-save after a reload: no id sent
        assert c.delete(f"/api/drafts/{saved}", headers=H("noor")).status_code == 204
    got = outcomes_of(db)
    assert [(o["attrs"]["app.draft_outcome"], o["attrs"]["app.link"], o["attrs"]["app.draft_id"]) for o in got] == [("edited", "linked", proposal["draftId"])] * 2 + [("discarded", "linked", proposal["draftId"])]
    assert len({o["session_id"] for o in got}) == 1 and got[0]["session_id"]


@pytest.mark.parametrize(
    "forged",
    ["0" * 32, "0123456789abcdef0123456789abcdeg", "not-an-id", "A" * 32, "a" * 33, "", "x" * 5000, 12345, ["a"], {"id": 1}, True],
    ids=["unknown", "not-hex", "text", "uppercase", "long", "empty", "huge", "number", "list", "object", "bool"],
)
def test_a_forged_or_malformed_id_saves_normally_and_is_flagged_unverified(db, forged):
    with TestClient(make_app(db)) as c:
        saved = save(c, forged, "coach")
        assert len(c.get("/api/drafts", headers=H("noor")).json()["drafts"]) == 1  # saved all the same
    (outcome,) = outcomes_of(db)
    assert outcome["attrs"] == {"app.saved_draft_id": saved.replace("-", ""), "app.link": "unverified", "app.draft_outcome": "accepted", "app.draft_source": "coach"}
    assert outcome["session_id"] is None


def test_another_persons_proposal_id_does_not_link(db):
    with TestClient(make_app(db)) as c:
        _, proposal = propose(c, "noor")
        save(c, proposal["draftId"], "coach", pid="imani")  # imani presents noor's id
        save(c, proposal["draftId"], "coach", pid="noor")
    imani, noor = outcomes_of(db)
    assert imani["attrs"]["app.link"] == "unverified" and "app.draft_id" not in imani["attrs"] and imani["session_id"] is None
    assert noor["attrs"]["app.link"] == "linked"


def test_after_a_restart_the_session_survives_in_the_database_so_a_save_is_still_linked(db):
    with TestClient(make_app(db)) as c:
        sid, proposal = propose(c)
    proposed = next(r for r in rows(db) if r["event_type"] == "draft_proposed")
    with TestClient(make_app(db)) as c2:  # a restart: a new process, the same database (the old in-memory store lost the session here)
        assert session_count(c2) == 1 and c2.app.state.sessions.get(sid, "noor") is not None  # the session is in the database, so it outlives the process
        saved = save(c2, proposal["draftId"], "coach-edited")
        # the same saved goal, edited and saved again: every save is a row, all with the same draft_id
        save(c2, proposal["draftId"], "coach-edited", saved_id=saved, description="Reworded")
        save(c2, ..., "coach-edited", saved_id=saved, description="Reworded twice")  # no id sent: the earlier link is reused
        assert c2.delete(f"/api/drafts/{saved}", headers=H("noor")).status_code == 204
    got = outcomes_of(db)
    assert [(o["attrs"]["app.draft_outcome"], o["attrs"]["app.link"], o["attrs"]["app.draft_id"]) for o in got] == [("edited", "linked", proposal["draftId"])] * 3 + [("discarded", "linked", proposal["draftId"])]
    assert {o["session_id"] for o in got} == {proposed["session_id"]}  # the proposing session, from the proposal row
    assert audit.verify(db.engine(), []).ok


def test_a_live_session_stays_linked_and_only_a_gone_one_becomes_proposed(db):
    with TestClient(make_app(db)) as c:
        _, proposal = propose(c)
        save(c, proposal["draftId"], "coach")  # the session still exists and is noor's
        c.app.state.sessions.clear()  # a reset: the session is gone
        save(c, proposal["draftId"], "coach")
    assert [o["attrs"]["app.link"] for o in outcomes_of(db)] == ["linked", "proposed"]


def test_a_gone_session_with_no_proposal_row_stays_unverified(db):
    with TestClient(make_app(db)) as c:
        _, proposal = propose(c)
        c.app.state.sessions.clear()
        saved = save(c, "0" * 32, "coach")  # well-formed, but no draft_proposed row has it
    (outcome,) = outcomes_of(db)
    assert outcome["attrs"] == {"app.saved_draft_id": saved.replace("-", ""), "app.link": "unverified", "app.draft_outcome": "accepted", "app.draft_source": "coach"}
    assert outcome["session_id"] is None and proposal


def test_another_persons_id_with_the_session_gone_records_only_proposed(db):
    """Accepted per Jeff's review: once the session is gone nothing can say whose it was (the log holds no user
    id), so imani presenting noor's proposal id is recorded as `proposed`: the proposal is proven, the person
    is not. `linked` is the only value that claims the person was checked, and it needs the live session."""
    with TestClient(make_app(db)) as c:
        _, proposal = propose(c, "noor")
        c.app.state.sessions.clear()
        save(c, proposal["draftId"], "coach", pid="imani")
    (outcome,) = outcomes_of(db)
    assert outcome["attrs"]["app.link"] == "proposed" and outcome["attrs"]["app.draft_id"] == proposal["draftId"]
    assert "app.link" in outcome["attrs"] and outcome["attrs"]["app.link"] != "linked"


def test_a_self_goal_or_a_malformed_id_is_not_looked_up_at_all(db, monkeypatch):
    calls = []
    real = audit.proposal_session
    monkeypatch.setattr(audit, "proposal_session", lambda d: calls.append(d) or real(d))
    with TestClient(make_app(db)) as c:
        _, proposal = propose(c)
        save(c, proposal["draftId"], "self")
        save(c, "not-an-id", "coach")
        save(c, ..., "coach")
        assert calls == []
        save(c, proposal["draftId"], "coach")
        assert calls == [proposal["draftId"]]  # one lookup for one coach save


def test_a_failing_lookup_never_fails_the_save(db, monkeypatch):
    with TestClient(make_app(db)) as c:
        _, proposal = propose(c)
        monkeypatch.setattr(audit, "proposal_session", lambda d: (_ for _ in ()).throw(OSError("db busy")))
        save(c, proposal["draftId"], "coach")  # asserts 200
    assert outcomes_of(db)[-1]["attrs"]["app.link"] == "unverified"


def test_the_lookup_is_one_indexed_query(db):
    """The draft-link lookup (engine-specific, the dialect hook) is served by ix_audit_events_proposal on both engines."""
    with TestClient(make_app(db)):
        pass
    engine = db.engine()
    assert "ix_audit_events_proposal" in db.query_plan(audit.proposal_session_query("0" * 32, engine))
    engine.dispose()


def test_a_self_written_draft_has_no_link_and_an_id_on_a_self_draft_is_not_trusted(db):
    with TestClient(make_app(db)) as c:
        _, proposal = propose(c)
        mine = save(c, ..., "self")  # sends no id
        sneaky = save(c, proposal["draftId"], "self")
    plain, flagged = outcomes_of(db)
    assert plain["attrs"] == {"app.saved_draft_id": mine.replace("-", ""), "app.draft_outcome": "saved", "app.draft_source": "self"} and plain["session_id"] is None
    assert flagged["attrs"]["app.link"] == "unverified" and "app.draft_id" not in flagged["attrs"] and sneaky


def test_a_revision_save_links_or_flags_the_same_way(db):
    with TestClient(make_app(db)) as c:
        _, proposal = propose(c)
        filed = next(g for p in c.get("/api/career-runway/goals", headers=H("noor")).json()["periods"] if p["current"] for g in p["goals"])
        body = {"description": "A revised goal.", "category": filed["category"], "measure": filed["measure"], "startDate": filed["startDate"], "dueDate": filed["dueDate"], "status": filed["status"], "initiatives": filed["initiatives"], "source": "coach-edited"}
        url = f"/api/career-runway/goals/{filed['ref']}/revision"
        assert c.put(url, json={**body, "draftId": proposal["draftId"]}, headers=H("noor")).status_code == 200
        assert c.put(url, json={**body, "draftId": "0" * 32}, headers=H("noor")).status_code == 200
        assert c.delete(url, headers=H("noor")).status_code == 204
    linked, unverified, discarded = outcomes_of(db)
    assert (linked["attrs"]["app.link"], linked["attrs"]["app.draft_id"]) == ("linked", proposal["draftId"])
    assert unverified["attrs"]["app.link"] == "unverified" and "app.draft_id" not in unverified["attrs"]
    assert discarded["attrs"]["app.link"] == "unverified"  # a discard copies the latest save's link (here the forged id's)


def test_the_live_coachs_draft_gets_an_id_too(db, monkeypatch):
    from test_live_coach import reply

    model = Model()
    with TestClient(live_app(db, monkeypatch, model, exporter="none")) as c:
        model.replies += [reply(model_out()), reply(model_out(kind="draft", step="draft", question="Adjust?", labels=FOLLOW, draft=DRAFT))]
        sid = new_session(c)
        post(c, sid, {"type": "start"})
        proposal = post(c, sid, {"type": "choose", "optionId": "o1"}).json()["session"]["proposal"]
        saved = save(c, proposal["draftId"], "coach")
    (outcome,) = outcomes_of(db)
    assert proposal["generatedBy"] == "claude_live" and outcome["attrs"]["app.link"] == "linked" and saved
    assert [json.loads(r["attrs"])["app.draft_id"] for r in rows(db) if r["event_type"] == "draft_proposed"] == [proposal["draftId"]]


# -- guards on the proposal lookup, and no laundering of a link ------------------------------------


def test_the_draft_proposed_entry_in_the_allow_list_is_exactly_the_draft_id():
    """The lookup matches the whole attrs text of a draft_proposed row (audit.proposal_session_query), served by
    ix_audit_events_proposal. An attribute added to draft_proposed would make every lookup miss, and every coach
    save would then read `unverified`. app.audit_write_failed is a span-only flag that is never in a row."""
    row_keys = set(ALLOW.spans[ALLOW.audit_events["draft_proposed"]]) - {"app.audit_write_failed"}
    assert row_keys == {"app.draft_id"}, "update the proposal lookup (whole-attrs match) and ix_audit_events_proposal"


def lookups(engine):
    """The SQL statements that look a proposal up (they name the draft_proposed event type), as they run."""
    seen: list[str] = []

    def spy(conn, cursor, statement, parameters, context, executemany):
        if "draft_proposed" in statement and statement.lstrip().upper().startswith("SELECT"):
            seen.append(statement)

    event.listen(engine, "before_cursor_execute", spy)
    return seen


def test_an_unverified_goal_re_saved_without_an_id_stays_unverified(db):
    with TestClient(make_app(db)) as c:
        _, proposal = propose(c)
        saved = save(c, "0" * 32, "coach")  # unverified: no proposal has this id
        save(c, ..., "coach-edited", saved_id=saved, description="Reworded")  # no id sent
        assert c.delete(f"/api/drafts/{saved}", headers=H("noor")).status_code == 204
    got = outcomes_of(db)
    assert [(o["attrs"]["app.draft_outcome"], o["attrs"]["app.link"]) for o in got] == [("accepted", "unverified"), ("edited", "unverified"), ("discarded", "unverified")]
    assert all("app.draft_id" not in o["attrs"] and o["session_id"] is None for o in got) and proposal  # never upgraded


def test_a_linked_goal_re_saved_after_the_session_ended_stays_linked_and_no_lookup_runs(db):
    with TestClient(make_app(db)) as c:
        _, proposal = propose(c)
        saved = save(c, proposal["draftId"], "coach")  # linked: the session is live and noor's
        c.app.state.sessions.clear()  # the session ends
        seen = lookups(c.app.state.drafts.engine)
        save(c, ..., "coach-edited", saved_id=saved, description="Reworded")  # no id: copies the earlier link
        assert c.delete(f"/api/drafts/{saved}", headers=H("noor")).status_code == 204
        assert seen == []  # the no-id path never repeats the proposal lookup (no query on draft_proposed ran)
        save(c, proposal["draftId"], "coach")  # control: sending the id does look it up (and now reads proposed)
        assert len(seen) == 1
    got = outcomes_of(db)
    assert [(o["attrs"]["app.draft_outcome"], o["attrs"]["app.link"]) for o in got] == [("accepted", "linked"), ("edited", "linked"), ("discarded", "linked"), ("accepted", "proposed")]
    assert {o["attrs"]["app.draft_id"] for o in got} == {proposal["draftId"]}


def test_the_no_id_path_calls_no_lookup_function_either(db, monkeypatch):
    with TestClient(make_app(db)) as c:
        _, proposal = propose(c)
        saved = save(c, proposal["draftId"], "coach")
        monkeypatch.setattr(audit, "proposal_session", lambda d: pytest.fail("the lookup ran on a save that sent no id"))
        save(c, ..., "coach-edited", saved_id=saved, description="Reworded")
        assert c.delete(f"/api/drafts/{saved}", headers=H("noor")).status_code == 204
    assert [o["attrs"]["app.link"] for o in outcomes_of(db)] == ["linked", "linked", "linked"]
