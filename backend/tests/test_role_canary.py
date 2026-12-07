"""G-12 for the role context: a canary in a stored role description and a canary in a person's
SuccessFactors goal data go through a full live-coach turn and appear in no log (DEBUG, every logger),
no span (console exporter and the OTLP sink), no audit row and no captured stdout or stderr. They do
appear in the model request: that is the point of them. Same pattern as test_telemetry.py."""

from __future__ import annotations

import json
import logging
import sqlite3

import httpx2
import pytest
from fastapi.testclient import TestClient
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from app import telemetry
from app.rolecontext.model import RoleContextRecord
from app.rolecontext.titles import normalise_title
from app.telemetry import allowlist

from conftest import H
from fake_otlp import FakeOtlp
from test_live_coach import out, reply
from test_role_context_session import blocks, fake_of, session_of
from test_telemetry import Model, live_app, new_session, post

C_JD = "CANARYjdtext8c21"
C_GOAL = "CANARYgoaltext47ae"
C_METRIC = "CANARYgoalmeasure9d03"
C_TITLE = "CANARYtitle3b5f"
CANARIES = (C_JD, C_GOAL, C_METRIC, C_TITLE)


def leaked(spans, caplog, captured) -> dict[str, set[str]]:
    formatter = logging.Formatter("%(name)s %(levelname)s %(message)s")
    streams = {
        "spans": "\n".join(s.to_json() for s in spans.get_finished_spans()),
        "logs": "\n".join(formatter.format(r) for r in caplog.records),
        "stdout": captured.out,
        "stderr": captured.err,
    }
    found = {k: {c for c in CANARIES if c in text} for k, text in streams.items()}
    return {k: v for k, v in found.items() if v}


@pytest.mark.parametrize("exporter", ["console", "otlp"])
def test_role_and_goal_canaries_never_reach_a_log_a_span_an_audit_row_or_stdout(exporter, tmp_path, monkeypatch, caplog, capfd):
    endpoint = FakeOtlp()
    monkeypatch.setenv("LANGFUSE_HOST", endpoint.host)
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk-lf-canary")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk-lf-canary")
    caplog.set_level(logging.DEBUG)  # the root logger: every logger, at DEBUG
    model = Model()
    monkeypatch.setenv("EXISTING_GOALS_FIELDS", "name,metric")  # the metric canary must be sent for the "never logged" check to mean anything
    app = live_app(tmp_path, monkeypatch, model, exporter=exporter)
    spans = InMemorySpanExporter()
    with TestClient(app) as c:
        telemetry.attach_exporter(spans)
        # The canary in a stored role description (all three sections) ...
        repo = c.app.state.role_contexts
        rec = repo.get(normalise_title("Data Engineer"))
        repo.upsert(RoleContextRecord(**{**rec.__dict__, "sections": {k: f"{C_JD} {v}" for k, v in rec.sections.items()}}))
        # ... and in the person's goals (Goal Description and Measure of Success) in the mock SuccessFactors data.
        for goals in fake_of(c.app).goals.values():
            for g in goals:
                if g["userId"] == "noor":
                    g["name"] = f"{C_GOAL} {g['name']}"  # first: names and measures are capped (200, 400)
                    g["metric"] = f"{C_METRIC} {g['metric']}"
        fake_of(c.app).users["noor"]["title"] = "Data Engineer"

        draft = {"description": "Improve how I run our pipelines.", "measure": "By 31 December 2027, nightly loads are checked.", "category": "Skills Development", "initiatives": []}
        model.replies += [
            reply(out()),
            reply(out(kind="answer_then_question", message="A measure names what you will check.")),
            reply(out(step="draft", kind="draft", message="Here is a first draft.", question="Anything to adjust?", draft=draft)),
        ]
        sid = new_session(c)
        for event in [{"type": "start"}, {"type": "text", "text": "What makes a goal measurable?"}, {"type": "choose", "optionId": "o1"}]:
            assert post(c, sid, event).status_code == 200
        assert c.get("/api/role-context", headers=H("noor")).status_code == 200  # the card's own read
        assert c.get("/api/career-runway/goals", headers=H("noor")).status_code == 200

    # The canaries really were in play, and only the model request carries them.
    assert all(any(x in b for b in model.bodies) for x in (C_JD, C_GOAL, C_METRIC))
    for b in model.bodies:
        first, second = blocks(b)
        assert C_JD in first and C_GOAL in first and not any(x in second for x in CANARIES)
        assert not any(x in json.loads(b)["system"] for x in CANARIES)
        assert session_of(b)["existing_goals"]

    finished = spans.get_finished_spans()
    assert [s.name for s in finished].count("gen_ai.chat") == 3
    captured = capfd.readouterr()
    if exporter == "console":
        assert "coach.turn" in captured.out
    else:
        assert not [x for r in endpoint.requests for x in CANARIES if x.encode() in r["body"]]
    endpoint.close()
    assert any(r.name == "goal_coach.live" for r in caplog.records)  # the live coach really logged
    assert leaked(spans, caplog, captured) == {}

    con = sqlite3.connect(tmp_path / "t.db")
    con.row_factory = sqlite3.Row
    table = [dict(r) for r in con.execute("SELECT * FROM audit_events ORDER BY id")]
    con.close()
    dump = json.dumps(table)
    assert len(table) >= 6 and not [x for x in CANARIES if x in dump]
    allow = allowlist.load()
    assert not [r for r in table if allow.span_violation(allow.audit_events[r["event_type"]], json.loads(r["attrs"]))]


def test_negative_control_the_detector_sees_a_canary(tmp_path, caplog, capfd):
    """If the leak check could not see a canary it would pass for the wrong reason."""
    caplog.set_level(logging.DEBUG)
    logging.getLogger("goal_coach.role_context").warning("title=%s", C_TITLE)
    assert leaked(InMemorySpanExporter(), caplog, capfd.readouterr()) == {"logs": {C_TITLE}}


def test_a_failed_model_turn_and_a_failed_successfactors_read_log_no_role_or_goal_text(tmp_path, monkeypatch, caplog, capfd):
    caplog.set_level(logging.DEBUG)
    model = Model()
    app = live_app(tmp_path, monkeypatch, model, exporter="console")
    with TestClient(app) as c:
        for goals in fake_of(c.app).goals.values():
            for g in goals:
                g["name"] = f"{C_GOAL} {g['name']}"
        model.replies += [httpx2.ConnectError(C_TITLE), reply(out(), stop_reason="refusal", stop_details={"type": "refusal", "category": "cyber", "explanation": C_GOAL})]
        sid = new_session(c)
        assert post(c, sid, {"type": "start"}).status_code == 200
        assert post(c, sid, {"type": "start"}).status_code == 200
    text = "\n".join(r.getMessage() for r in caplog.records) + capfd.readouterr().out
    assert C_GOAL not in text and C_TITLE not in text
