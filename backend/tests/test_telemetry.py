"""Proof that G-12 holds: goal text, coaching text, prompts and completions never reach a log or a
trace. Every model call is mocked; nothing here calls a model or a collector.

- test_no_canary_reaches_any_log_or_trace: unique canaries in the person's input, the model's output,
  the persona, the draft, an exception's message and OTEL_RESOURCE_ATTRIBUTES, through full
  conversations (normal, question, out of scope, invalid output, refusal, API error, timeout,
  connection error, handover at the draft step, an uncaught exception, and scripted mode), with the
  console exporter and with otlp to a fake endpoint. Spans, log records, stdout, stderr and
  uvicorn's access log are captured, and no canary may appear. For otlp the canaries also include
  the Langfuse public and secret keys and the Basic auth header built from them, and the bytes
  actually sent to the endpoint must carry no content canary.
- The global tracer provider stays the proxy, and no OpenTelemetry log handler is attached.
- Every emitted key is on allowlist.yaml with a valid value; forbidden keys never appear; a span
  made by bypassing the wrapper is dropped; a free-text value is refused.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import sqlite3
import uuid
from dataclasses import replace

import httpx
import httpx2
import pytest
from fastapi.testclient import TestClient
from opentelemetry import trace
from opentelemetry._logs import get_logger_provider
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from app import telemetry
from app.coach import personas
from app.coach.live import coach as live
from app.llm import make_async_client, make_client
from app.settings import Settings
from app.telemetry import allowlist
from app.web import create_app

from conftest import H
from fake_otlp import FakeOtlp
from test_live_coach import ENV, out, reply

C_USER = "CANARYuser7f3a"
C_MODEL = "CANARYmodel91bd"
C_PERSONA = "CANARYpersona2c4e"
C_DRAFT = "CANARYdraft55aa"
C_EXC = "CANARYexception0d1f"
C_RES = "CANARYresource6b2c"
C_PK = "CANARYpubkey4e8b"  # the Langfuse public and secret keys, and the header built from them
C_SK = "CANARYseckey19ac"
C_AUTH = base64.b64encode(f"{C_PK}:{C_SK}".encode()).decode()
CONTENT_CANARIES = (C_USER, C_MODEL, C_PERSONA, C_DRAFT, C_EXC, C_RES)
CANARIES = (*CONTENT_CANARIES, C_PK, C_SK, C_AUTH)
DRAFT = {"description": f"Strengthen how I calm guests during boarding {C_DRAFT}.", "measure": f"By 31 December 2027, three crewmembers give feedback {C_DRAFT}.", "category": "Values & Leadership Principles", "initiatives": []}
FOLLOW = (f"Clearer measure {C_MODEL}", "Narrow the scope", "Add a checkpoint", "Change the focus")


def model_out(**kw):
    return out(message=kw.pop("message", f"Noted {C_MODEL}"), question=kw.pop("question", f"Where does your effort go {C_MODEL}?"), **kw)


class Model:
    """The mocked Foundry deployment: replies from a queue; every request body is kept."""

    def __init__(self) -> None:
        self.replies: list = []
        self.bodies: list[str] = []

    def handler(self, request: httpx2.Request) -> httpx2.Response:
        self.bodies.append(request.content.decode())
        r = self.replies.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def live_app(tmp_path, monkeypatch, model: Model, exporter: str = "console"):
    monkeypatch.setenv("GOAL_COACH_MODE", "live")
    monkeypatch.setenv("TELEMETRY_EXPORTER", exporter)
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    client = make_async_client(ENV, http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(model.handler)), max_retries=0)
    monkeypatch.setattr(live, "make_async_client", lambda env, **_: client)
    return create_app(Settings(db_url=getattr(tmp_path, "url", None) or f"sqlite:///{tmp_path}/t.db", dist_dir=None, scripted_delay=False))  # a conftest `db` or a plain folder


def post(c, sid, event, pid="noor"):
    r = c.post(f"/api/coach/sessions/{sid}/events", headers=H(pid), json={"event": event, "pace": "reduced"})
    return r


def new_session(c, pid="noor") -> str:
    return c.post("/api/coach/sessions", headers=H(pid)).json()["session"]["id"]


# -- uvicorn's own HTTP protocol, driven in memory (binding a port isn't allowed in the sandbox) -----


class _Transport:
    def __init__(self) -> None:
        self.buffer = b""
        self.closed = False

    def get_extra_info(self, name, default=None):
        return {"sockname": ("127.0.0.1", 8000), "peername": ("127.0.0.1", 50123)}.get(name, default)

    def write(self, data: bytes) -> None:
        self.buffer += data

    def close(self) -> None:
        self.closed = True

    def is_closing(self) -> bool:
        return self.closed

    def pause_reading(self) -> None:
        pass

    def resume_reading(self) -> None:
        pass

    def set_protocol(self, protocol) -> None:
        pass


async def via_uvicorn(app, method: str, path: str, body: dict | None = None, persona: str = "noor") -> bytes:
    """One request through uvicorn's H11Protocol, so its access log and error logging run for real."""
    from uvicorn.config import Config
    from uvicorn.protocols.http.h11_impl import H11Protocol
    from uvicorn.server import ServerState

    config = Config(app=app, lifespan="off", log_config=None, access_log=True)
    config.load()
    protocol = H11Protocol(config=config, server_state=ServerState(), app_state={})
    transport = _Transport()
    protocol.connection_made(transport)  # type: ignore[arg-type]
    data = json.dumps(body).encode() if body is not None else b""
    head = (
        f"{method} {path} HTTP/1.1\r\nHost: testserver\r\nContent-Type: application/json\r\n"
        f"Content-Length: {len(data)}\r\nX-Demo-Persona: {persona}\r\nConnection: close\r\n\r\n"
    )
    protocol.data_received(head.encode() + data)
    for _ in range(500):
        if transport.closed:
            break
        await asyncio.sleep(0.01)
    return transport.buffer


# -- the canary test --------------------------------------------------------------------------


def leaks(spans, caplog, captured) -> dict[str, set[str]]:
    """Which canaries appear in which captured stream. The canary test needs this empty; the negative
    controls below need it not to be, which proves the detection can see a leak."""
    formatter = logging.Formatter("%(name)s %(levelname)s %(message)s")  # includes any traceback
    streams = {
        "spans": "\n".join(s.to_json() for s in spans.get_finished_spans()) if spans is not None else "",
        "logs": "\n".join(formatter.format(r) for r in caplog.records),
        "stdout": captured.out,
        "stderr": captured.err,
    }
    found = {name: {c for c in CANARIES if c in text} for name, text in streams.items()}
    return {name: hits for name, hits in found.items() if hits}


def canary_persona(monkeypatch) -> None:
    monkeypatch.setattr(personas, "PERSONAS", tuple(replace(p, first_name=C_PERSONA, role_title=f"Data engineer {C_PERSONA}", team=C_PERSONA) if p.id == "noor" else p for p in personas.PERSONAS))


@pytest.mark.parametrize("exporter", ["console", "otlp"])
def test_no_canary_reaches_any_log_or_trace(exporter, tmp_path, monkeypatch, caplog, capfd):
    endpoint = FakeOtlp()
    monkeypatch.setenv("LANGFUSE_HOST", endpoint.host)  # set for console too: it must never print them
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", C_PK)
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", C_SK)
    monkeypatch.setenv("OTEL_RESOURCE_ATTRIBUTES", f"canary={C_RES},service.name={C_RES}")
    monkeypatch.setenv("OTEL_SERVICE_NAME", C_RES)
    canary_persona(monkeypatch)
    caplog.set_level(logging.DEBUG)
    model = Model()
    app = live_app(tmp_path, monkeypatch, model, exporter=exporter)
    spans = InMemorySpanExporter()
    with TestClient(app) as c:
        filters = [telemetry.attach_exporter(spans)]

        # A: normal, an in-scope question, out of scope, invalid output, a connection error carrying a
        # canary, refusal (the second failure in a row: the scripted coach takes over).
        model.replies += [
            reply(model_out()),
            reply(model_out(kind="answer_then_question", message=f"A measure is checkable {C_MODEL}")),
            reply(model_out(kind="out_of_scope", scope="rating_or_evaluation", message=f"Outside what I help with {C_MODEL}")),
            reply(model_out(labels=(f"Only {C_MODEL}", "B", "C"))),
            reply(model_out(step="workDetail")),
            httpx2.ConnectError(C_EXC),
            reply(model_out(), stop_reason="refusal", stop_details={"type": "refusal", "category": "cyber", "explanation": C_MODEL}),
        ]
        sid = new_session(c)
        for event in [
            {"type": "start"},
            {"type": "text", "text": f"What makes a goal measurable {C_USER}?"},
            {"type": "text", "text": f"Rate my manager {C_USER}"},
            {"type": "choose", "optionId": "o1"},
            {"type": "text", "text": f"My own words {C_USER}"},
            {"type": "choose", "optionId": "o2"},
            {"type": "choose", "optionId": "o3"},
        ]:
            assert post(c, sid, event).status_code == 200
        r = post(c, sid, {"type": "choose", "optionId": "rhythm"})  # scripted from here on
        assert r.status_code == 200 and "coach" not in r.json()["session"]

        # B: a draft carrying canaries, then an API error (its body has a canary) and a timeout:
        # the handover keeps the draft; "another draft" makes no model call.
        model.replies += [
            reply(model_out()),
            reply(model_out(kind="draft", step="draft", message=f"Here is a draft {C_MODEL}", question=f"Adjust {C_MODEL}?", labels=FOLLOW, draft=DRAFT)),
            httpx2.Response(500, json={"type": "error", "error": {"type": "api_error", "message": C_MODEL}}),
            httpx2.ReadTimeout(C_EXC),
        ]
        sid = new_session(c)
        for event in [{"type": "start"}, {"type": "choose", "optionId": "o1"}, {"type": "choose", "optionId": "o1"}, {"type": "choose", "optionId": "o2"}, {"type": "regenerate"}]:
            assert post(c, sid, event).status_code == 200
        kept = post(c, sid, {"type": "regenerate"}).json()["session"]
        assert C_DRAFT in kept["proposal"]["description"]  # the canary is really in play
        # The person saves the coach's draft (canary text and all): its draft_outcome row is metadata only.
        saved = {"description": f"Calm guests {C_DRAFT}", "measure": f"Three crewmembers say so {C_DRAFT}", "category": "Skills Development", "startDate": "2027-01-01", "dueDate": "2027-12-31", "source": "coach", "draftId": kept["proposal"]["draftId"]}
        assert c.put(f"/api/drafts/{uuid.uuid4()}", headers=H("noor"), json=saved).status_code == 200
        # ... and once more after the session is gone (a restart): recorded as `proposed`, still no content.
        app.state.sessions.clear()
        assert c.put(f"/api/drafts/{uuid.uuid4()}", headers=H("noor"), json={**saved, "source": "coach-edited"}).status_code == 200

        # C: through uvicorn's own protocol, so its access log runs, with a canary in the body.
        model.replies += [reply(model_out()), reply(model_out(kind="answer_then_question", message=f"Answer {C_MODEL}"))]
        sid = new_session(c)
        c.portal.call(via_uvicorn, app, "POST", f"/api/coach/sessions/{sid}/events", {"event": {"type": "start"}})
        raw = c.portal.call(via_uvicorn, app, "POST", f"/api/coach/sessions/{sid}/events", {"event": {"type": "text", "text": f"Question {C_USER}"}})
        assert raw.startswith(b"HTTP/1.1 200") and C_MODEL.encode() in raw

        # D: an uncaught exception whose message is a canary, through the TestClient and uvicorn.
        real = app.state.make_coach

        class Exploding:
            async def respond(self, session, event, make_id):
                raise RuntimeError(f"boom {C_EXC} {C_USER}")

        app.state.make_coach = lambda pace: Exploding()
        sid = new_session(c)
        r = post(c, sid, {"type": "start"})
        assert r.status_code == 500 and C_EXC not in r.text
        raw = c.portal.call(via_uvicorn, app, "POST", f"/api/coach/sessions/{sid}/events", {"event": {"type": "start"}})
        assert raw.startswith(b"HTTP/1.1 500") and C_EXC.encode() not in raw
        app.state.make_coach = real
        # E: a turn refused with a 404 (no such session), the typed text a canary: a turn_failed row, no text.
        assert post(c, "0" * 32, {"type": "text", "text": f"Gone {C_USER}"}).status_code == 404
        # F: the kill switch flipped by an operator (python -m app.coach_mode): a coach_mode_changed row, a label and two modes.
        from app.coach_mode import set_mode

        assert set_mode(app.state.mode_store, "scripted", "ops-canary") == ("live", "scripted")
        assert set_mode(app.state.mode_store, "live", "ops-canary") == ("scripted", "live")

    assert any(C_USER in b for b in model.bodies) and any(C_PERSONA in b for b in model.bodies)  # canaries went in
    assert not model.replies  # every scripted reply was used

    finished = spans.get_finished_spans()
    names = [s.name for s in finished]
    assert names.count("coach.turn") >= 15 and names.count("gen_ai.chat") >= 10
    assert all(f.dropped == 0 for f in filters)
    captured = capfd.readouterr()
    if exporter == "console":
        assert "coach.turn" in captured.out  # the console exporter really printed the spans
    else:
        sent = endpoint.requests  # the shutdown flush sent them, so what Langfuse would have received is here
        assert endpoint.span_names().count("coach.turn") == names.count("coach.turn") and endpoint.span_names().count("gen_ai.chat") == names.count("gen_ai.chat")
        assert {r["path"] for r in sent} == {"/api/public/otel/v1/traces"}
        assert all(r["headers"]["authorization"] == f"Basic {C_AUTH}" for r in sent)  # the keys do travel, in the header only
        assert not [c for r in sent for c in CANARIES if c.encode() in r["body"]]  # and no content, no key, in the body
        assert "coach.turn" not in captured.out
    endpoint.close()
    assert any(r.name == "uvicorn.access" for r in caplog.records)  # the access log really ran
    assert any(r.getMessage() == "unhandled error: RuntimeError" for r in caplog.records)
    assert leaks(spans, caplog, captured) == {}

    # The audit table: no canary anywhere in it (every column), every row on the allow-list.
    con = sqlite3.connect(tmp_path / "t.db")
    con.row_factory = sqlite3.Row
    table = [dict(r) for r in con.execute("SELECT * FROM audit_events ORDER BY id")]
    con.close()
    dump = json.dumps(table)
    assert len(table) >= 30 and {r["event_type"] for r in table} == set(allowlist.load().audit_events)  # every event type was written (a live session start reads SuccessFactors as the person: its token exchange row)
    assert not [c for c in CANARIES if c in dump]
    # The saved canary goal is linked to its proposal by id, and the link carries no content.
    proposed = {json.loads(r["attrs"])["app.draft_id"]: r["session_id"] for r in table if r["event_type"] == "draft_proposed"}
    linked = [r for r in table if r["event_type"] == "draft_outcome" and json.loads(r["attrs"]).get("app.link") == "linked"]
    assert len(linked) == 1 and proposed[json.loads(linked[0]["attrs"])["app.draft_id"]] == linked[0]["session_id"]
    after_restart = [r for r in table if r["event_type"] == "draft_outcome" and json.loads(r["attrs"]).get("app.link") == "proposed"]
    assert len(after_restart) == 1 and json.loads(after_restart[0]["attrs"])["app.draft_id"] == json.loads(linked[0]["attrs"])["app.draft_id"]
    failed = [json.loads(r["attrs"]) for r in table if r["event_type"] == "turn_failed"]
    assert {"app.status_class": "5xx", "error.type": "RuntimeError"} in failed and {"app.status_class": "4xx", "error.type": "HTTPException"} in failed
    assert not [r for r in table if allowlist.load().span_violation(allowlist.load().audit_events[r["event_type"]], json.loads(r["attrs"]))]

    # Every emitted key is on the allow-list with a valid value; forbidden keys never appear.
    allow = allowlist.load()
    for s in finished:
        assert allow.span_violation(s.name, dict(s.attributes)) is None, s.name
        assert allow.resource_violation(dict(s.resource.attributes)) is None
        assert not set(s.attributes) & allow.forbidden and not s.events and not s.status.description
    assert {s.resource.attributes["service.name"] for s in finished} == {"goal-coach"}

    # The outcomes are there as categories.
    turns = [dict(s.attributes) for s in finished if s.name == "coach.turn"]
    kinds = {t.get("app.reply_kind") for t in turns}
    assert {"question", "answer_then_question", "out_of_scope", "draft", "scripted"} <= kinds
    assert {t.get("app.fallback_reason") for t in turns} >= {"invalid_output", "connection", "refusal", "api_error", "timeout"}
    assert sum(t.get("app.handover", False) for t in turns) == 2
    assert {t["error.type"] for t in turns if "error.type" in t} == {"RuntimeError"}
    chats = [dict(s.attributes) for s in finished if s.name == "gen_ai.chat"]
    assert {c.get("error.type") for c in chats} >= {"APIConnectionError", "InternalServerError", "APITimeoutError"}
    assert any(c.get("gen_ai.usage.input_tokens") == 100 for c in chats)
    session_ids = {t["app.session_id"] for t in turns}
    assert len(session_ids) == 4 and not session_ids & set(model.bodies)


def test_scripted_mode_spans_carry_no_typed_text(client, monkeypatch, capfd, caplog, tmp_path):
    monkeypatch.setenv("TELEMETRY_EXPORTER", "console")
    caplog.set_level(logging.DEBUG)
    app = create_app(Settings(db_url=f"sqlite:///{tmp_path}/t.db", dist_dir=None, scripted_delay=False))
    spans = InMemorySpanExporter()
    with TestClient(app) as c:
        telemetry.attach_exporter(spans)
        sid = new_session(c)
        for event in [{"type": "start"}, {"type": "choose", "optionId": "project"}, {"type": "text", "text": f"My project {C_USER}"}]:
            assert post(c, sid, event).status_code == 200
    turns = [dict(s.attributes) for s in spans.get_finished_spans() if s.name == "coach.turn"]  # not the audit.* spans
    assert len(turns) == 3 and {t["app.coach"] for t in turns} == {"scripted"} and {t["app.reply_kind"] for t in turns} == {"scripted"}
    captured = capfd.readouterr()
    for text in ("\n".join(s.to_json() for s in spans.get_finished_spans()), captured.out, captured.err, "\n".join(r.getMessage() for r in caplog.records)):
        assert C_USER not in text


# -- the provider, the handlers, the switch --------------------------------------------------


def test_the_global_provider_stays_the_proxy_and_no_otel_log_handler_is_attached(tmp_path, monkeypatch):
    monkeypatch.setenv("TELEMETRY_EXPORTER", "console")
    app = create_app(Settings(db_url=f"sqlite:///{tmp_path}/t.db", dist_dir=None, scripted_delay=False))
    with TestClient(app):
        assert telemetry.enabled()
        assert type(trace.get_tracer_provider()).__name__ == "ProxyTracerProvider"
        assert type(get_logger_provider()).__name__ == "ProxyLoggerProvider"  # no OTel logs pipeline
        loggers = [logging.getLogger()] + [lg for lg in logging.root.manager.loggerDict.values() if isinstance(lg, logging.Logger)]
        handlers = [h for lg in loggers for h in lg.handlers]
        assert not [h for h in handlers if type(h).__module__.startswith("opentelemetry")]
    assert not telemetry.enabled()  # shut down with the app


def test_telemetry_is_off_by_default(client):
    assert not telemetry.enabled()
    with telemetry.span("coach.turn", {"app.step": "draft"}) as s:
        s.set("app.step", "workType")  # a no-op handle: nothing is created
    assert type(s).__name__ == "_NoSpan"


def test_the_resource_is_pinned_and_ignores_the_environment(monkeypatch):
    monkeypatch.setenv("OTEL_RESOURCE_ATTRIBUTES", f"canary={C_RES}")
    monkeypatch.setenv("OTEL_SERVICE_NAME", C_RES)
    telemetry.init("console", environment="test")
    spans = InMemorySpanExporter()
    telemetry.attach_exporter(spans)
    with telemetry.span("coach.turn"):
        pass
    (s,) = spans.get_finished_spans()
    assert dict(s.resource.attributes) == {"service.name": "goal-coach", "service.version": telemetry.SERVICE_VERSION, "deployment.environment": "test"}


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT", "true"),
        ("OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT", "SPAN_ONLY"),
        ("OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT", "EVENT_ONLY"),
        ("OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT", "span_and_event"),
        ("OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT", "a-value-from-the-future"),
        ("OTEL_INSTRUMENTATION_OPENAI_V2_CAPTURE_MESSAGE_CONTENT", "enabled"),  # a differently named variable
        ("SOME_SDK_capture_content", "yes"),  # any case
        ("AZURE_TRACING_GEN_AI_CONTENT_RECORDING_ENABLED", "true"),
    ],
)
def test_a_content_capture_switch_stops_startup_naming_it_but_not_its_value(monkeypatch, tmp_path, name, value):
    monkeypatch.setenv(name, value)
    with pytest.raises(telemetry.TelemetryConfigError, match=name) as e:
        create_app(Settings(db_url=f"sqlite:///{tmp_path}/t.db", dist_dir=None, scripted_delay=False))
    assert value not in str(e.value).replace("NO_CONTENT", "")


@pytest.mark.parametrize("value", ["", "0", "false", "No", "NO_CONTENT", "  false  "])
def test_off_values_of_a_content_capture_switch_are_accepted(value):
    telemetry.check_environment({"OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT": value, "OTHER_CAPTURE_MESSAGE_CONTENT": value})


def test_an_unknown_exporter_is_refused(monkeypatch):
    monkeypatch.setenv("TELEMETRY_EXPORTER", "jaeger")
    with pytest.raises(ValueError, match="TELEMETRY_EXPORTER"):
        Settings()


def test_the_sdk_clients_own_tracing_and_propagation_are_off():
    for c in (make_client(ENV), make_async_client(ENV)):
        assert c._open_telemetry["traces"]["enabled"] is False and c._open_telemetry["propagation"] is False


def test_prompt_version_is_a_sha256_over_the_prompt_files():
    v = telemetry.prompt_version()
    assert len(v) == 64 and all(ch in "0123456789abcdef" for ch in v)
    assert [p.name for p in telemetry.PROMPT_FILES] == ["instructions.md", "input.schema.json", "output.schema.json", "agent_config.yaml"]


# -- the allow-list and the two lines of defence -----------------------------------------------


def _on():
    telemetry.init("console", environment="test")
    spans = InMemorySpanExporter()
    return spans, telemetry.attach_exporter(spans)


def test_the_wrapper_leaves_out_free_text_and_unlisted_keys():
    spans, _ = _on()
    with telemetry.span("coach.turn", {"app.step": "free text about my goal", "app.mode": "goal", "gen_ai.prompt": C_USER, "app.turn_index": True}) as s:
        s.set("app.reply_kind", f"question {C_MODEL}")
        s.set("app.coach", "live")
    (span,) = spans.get_finished_spans()
    assert set(span.attributes) == {"app.mode", "app.coach", "app.prompt_version", "app.duration_ms"}


def test_errors_carry_the_class_only_and_no_description_or_event():
    spans, _ = _on()
    with pytest.raises(KeyError):
        with telemetry.span("coach.turn"):
            raise KeyError(C_USER)

    class Custom(Exception):
        pass

    with pytest.raises(Custom):
        with telemetry.span("gen_ai.chat"):
            raise Custom(C_MODEL)
    turn, chat = spans.get_finished_spans()
    assert turn.attributes["error.type"] == "KeyError" and chat.attributes["error.type"] == "other"
    for s in (turn, chat):
        assert s.status.status_code.name == "ERROR" and not s.status.description and not s.events
        assert C_USER not in s.to_json() and C_MODEL not in s.to_json()


def test_an_unknown_span_name_is_refused():
    _on()
    with pytest.raises(telemetry.TelemetryConfigError):
        with telemetry.span("goal.text"):
            pass


@pytest.mark.parametrize(
    ("make", "rule"),
    [
        (lambda p, t: p.get_tracer("someone.else").start_span("coach.turn"), "tracer"),
        (lambda p, t: t.start_span("coach.turn", attributes={"gen_ai.prompt": C_USER}), "forbidden_key"),
        (lambda p, t: t.start_span("coach.turn", attributes={"app.step": f"free text {C_USER}"}), "invalid_value"),
        (lambda p, t: t.start_span("coach.turn", attributes={"app.note": C_USER}), "unknown_key"),
        (lambda p, t: t.start_span(f"goal {C_USER}"), "unknown_span"),
    ],
)
def test_a_span_made_by_bypassing_the_wrapper_is_dropped_at_export(make, rule, caplog):
    spans, flt = _on()
    state = telemetry._state
    span = make(state.provider, state.tracer)
    span.end()
    assert spans.get_finished_spans() == () and flt.dropped == 1
    assert caplog.records[-1].getMessage() == f"telemetry dropped a span: {rule}"


def test_events_and_status_descriptions_are_dropped_at_export():
    from opentelemetry.trace import Status, StatusCode

    spans, flt = _on()
    s = telemetry._state.tracer.start_span("coach.turn")
    s.add_event(C_USER)
    s.end()
    s = telemetry._state.tracer.start_span("coach.turn")
    s.set_status(Status(StatusCode.ERROR, C_MODEL))
    s.end()
    s = telemetry._state.tracer.start_span("coach.turn")
    s.record_exception(ValueError(C_EXC))
    s.end()
    assert spans.get_finished_spans() == () and flt.dropped == 3


@pytest.mark.parametrize(
    ("edit", "words"),
    [
        (lambda a: a["attributes"]["app.step"].update(regex="^.*$") or a["attributes"]["app.step"].pop("enum"), "isn't closed"),
        (lambda a: a["attributes"].__setitem__("app.note", {"type": "string", "regex": "[a-z]+"}), "anchored"),
        # The reviewer's three loose patterns, each of which would accept free text:
        (lambda a: a["attributes"].__setitem__("app.note", {"type": "string", "regex": r"^\D{1,200}$"}), "escape"),
        (lambda a: a["attributes"].__setitem__("app.note", {"type": "string", "regex": r"^[a-z\x20]{1,200}$"}), "character class"),
        (lambda a: a["attributes"].__setitem__("app.note", {"type": "string", "regex": "^[!-~]{1,200}$"}), "character class"),
        (lambda a: a["attributes"].__setitem__("app.note", {"type": "string", "regex": "^[a-z]{1,200}$"}), "the limit is 64"),
        (lambda a: a["attributes"].__setitem__("app.note", {"type": "string", "regex": "^[a-z]+$"}), "unbounded"),
        (lambda a: a["attributes"].__setitem__("app.note", {"type": "string", "regex": "^[A-z]{1,9}$"}), "range"),
        (lambda a: a["attributes"].__setitem__("app.note", {"type": "string", "regex": "^[a-z]{1,100}$", "hash": True}), "lowercase hex"),
        (lambda a: a["attributes"].__setitem__("app.note", {"type": "string"}), "exactly one of enum or regex"),
        (lambda a: a["attributes"].__setitem__("app.count", {"type": "int"}), "min and max"),
        (lambda a: a["forbidden"].append("app.step"), "also allowed"),
        (lambda a: a["spans"]["coach.turn"].append("app.unlisted"), "no rule"),
    ],
)
def test_the_allowlist_file_is_checked(tmp_path, edit, words):
    import yaml

    data = yaml.safe_load(allowlist.PATH.read_text())
    edit(data)
    path = tmp_path / "allowlist.yaml"
    path.write_text(yaml.safe_dump(data))
    with pytest.raises(allowlist.TelemetryConfigError, match=words):
        allowlist.load(path)


def test_every_allowed_string_rule_is_closed():
    allow = allowlist.load()
    for key, rule in allow.attributes.items():
        if rule.type == "string":
            assert rule.enum is not None or allowlist.closed_regex(rule.regex.pattern)[0] <= allowlist.MAX_HASH_LENGTH, key
            assert not rule.ok("a sentence that could be goal text"), key
            assert not rule.ok("x" * 129), key


# -- negative controls: the canary test can fail ------------------------------------------------


def test_control_a_debug_sdk_logger_leaks_the_prompt_and_the_detector_sees_it(tmp_path, monkeypatch, caplog, capfd):
    """With the anthropic SDK's logger at DEBUG (what ANTHROPIC_LOG=debug does), its request logging
    carries the prompt: the canary detector must find it. The logger is put back afterwards."""
    canary_persona(monkeypatch)
    caplog.set_level(logging.DEBUG)
    model = Model()
    model.replies += [reply(model_out()), reply(model_out(kind="answer_then_question", message=f"Answer {C_MODEL}"))]
    app = live_app(tmp_path, monkeypatch, model, exporter="none")
    sdk = logging.getLogger("anthropic")
    pinned = sdk.level
    try:
        sdk.setLevel(logging.DEBUG)
        with TestClient(app) as c:
            sid = new_session(c)
            post(c, sid, {"type": "start"})
            post(c, sid, {"type": "text", "text": f"Question {C_USER}"})
    finally:
        sdk.setLevel(pinned)
    assert pinned == logging.WARNING and sdk.level == logging.WARNING  # left pinned, as the app sets it
    found = leaks(None, caplog, capfd.readouterr())
    assert {C_USER, C_PERSONA} <= found.get("logs", set())


def test_control_b_without_content_free_errors_the_exception_canary_leaks_and_the_detector_sees_it(tmp_path, monkeypatch, caplog, capfd):
    """Without ContentFreeErrors, uvicorn logs the traceback of an uncaught exception, message and all:
    the canary detector must find it. Only this test's own app is changed."""
    from app.web import ContentFreeErrors

    caplog.set_level(logging.DEBUG)
    app = create_app(Settings(db_url=f"sqlite:///{tmp_path}/t.db", dist_dir=None, scripted_delay=False))
    app.user_middleware = [m for m in app.user_middleware if m.cls is not ContentFreeErrors]

    class Exploding:
        async def respond(self, session, event, make_id):
            raise RuntimeError(f"boom {C_EXC}")

    with TestClient(app, raise_server_exceptions=False) as c:
        app.state.make_coach = lambda pace: Exploding()
        sid = new_session(c)
        raw = c.portal.call(via_uvicorn, app, "POST", f"/api/coach/sessions/{sid}/events", {"event": {"type": "start"}})
    assert raw.startswith(b"HTTP/1.1 500")
    found = leaks(None, caplog, capfd.readouterr())
    assert C_EXC in found.get("logs", set())
    # The app as shipped keeps the middleware, so this leak is closed (the canary test proves it).
    assert any(m.cls is ContentFreeErrors for m in create_app(Settings(db_url=f"sqlite:///{tmp_path}/u.db", dist_dir=None, scripted_delay=False)).user_middleware)


# -- SuccessFactors token exchanges (Track 3): the assertion, its signature and the token are canaries --


def test_sf_token_exchange_leaks_no_assertion_signature_or_token(tmp_path, caplog, capfd):
    """The assertion XML, its base64 form, its SignatureValue and the access token never reach a log,
    a span, stdout or stderr, on success, on a refusal whose body echoes them, and on a transport
    error whose message carries them. A token exchange's span carries only flow, outcome, duration
    and the error class."""
    import sqlite3

    caplog.set_level(logging.DEBUG)
    with TestClient(create_app(Settings(db_url=f"sqlite:///{tmp_path}/t.db", dist_dir=None, scripted_delay=False))):
        _sf_exchanges(tmp_path, caplog, capfd)


def _sf_exchanges(tmp_path, caplog, capfd):
    import sqlite3

    from app.coach.reference import PLAN_YEAR
    from app.connectors.config import load_sf
    from app.connectors.successfactors.provider import SfSession
    from app.connectors.successfactors.token import SamlBearerProvider
    from app.connectors.successfactors.web import SuccessFactorsAccess
    from lxml import etree
    from sf_keys import local_signing_key

    spans, _ = _on()
    seen: list[httpx.Request] = []

    class Recording(httpx.BaseTransport):
        def __init__(self, inner) -> None:
            self.inner = inner

        def handle_request(self, request):
            seen.append(request)
            return self.inner.handle_request(request)

    # Success, through the whole mock stack (real signer, fake SuccessFactors, a real read).
    acc = SuccessFactorsAccess(load_sf({}), current_year=PLAN_YEAR, wrap=lambda t, _name: Recording(t))
    acc.career_runway("noor").goals_for("noor")
    tokens = list(acc.fake.tokens)
    acc.close()

    # Refusal whose body echoes the assertion, and a transport error carrying the base64 assertion.
    key = local_signing_key()
    echoed: list[str] = []

    def refuse(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        form = request.content.decode()
        echoed.append(form)
        return httpx.Response(400, json={"error": {"code": "invalid_grant", "message": {"value": form}}}, request=request)

    def drop(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        raise httpx.ConnectError(f"cannot reach {request.content.decode()}")

    for handler in (refuse, drop):
        p = SamlBearerProvider(httpx.Client(transport=httpx.MockTransport(handler)), company_id="CO", client_id="k", issuer="i", audience="a", token_url="https://api-sf.x.invalid/oauth/token", key=key, mode="mock")
        with pytest.raises(Exception):
            p.get_token(SfSession("noor", "s", 4e9))

    canaries: set[str] = set(tokens)
    for r in seen:
        if r.url.path == "/oauth/token":
            b64 = parse_qs_one(r.content.decode(), "assertion")
            xml = base64.b64decode(b64)
            canaries |= {b64, xml.decode(), etree.fromstring(xml).findtext(".//{http://www.w3.org/2000/09/xmldsig#}SignatureValue")}
    assert len(canaries) >= 1 + 3 * 3 and all(len(c) > 20 for c in canaries) and tokens  # really in play

    finished = spans.get_finished_spans()
    exchanges = [s for s in finished if s.name == "sf.token_exchange"]
    assert [dict(s.attributes).get("app.token_outcome") for s in exchanges] == ["issued", "refused", "unavailable"]
    allow = allowlist.load()
    for s in exchanges:
        assert allow.span_violation(s.name, dict(s.attributes)) is None
        assert set(s.attributes) <= {"app.sf_flow", "app.sf_mode", "app.token_outcome", "app.duration_ms", "error.type"} and not s.events and not s.status.description
    assert [s.attributes.get("error.type") for s in exchanges] == [None, "ConnectorError", "Unavailable"]
    captured = capfd.readouterr()
    text = {
        "spans": "\n".join(s.to_json() for s in finished),
        "logs": "\n".join(logging.Formatter("%(name)s %(levelname)s %(message)s").format(r) for r in caplog.records),
        "stdout": captured.out,
        "stderr": captured.err,
    }

    def found(streams: dict[str, str]) -> dict[str, int]:
        return {name: sum(c in body for c in canaries) for name, body in streams.items() if any(c in body for c in canaries)}

    assert found(text) == {}
    # The audit log is a fourth store: the whole table, every column, holds none of them either, and
    # the three exchanges are there as rows with only the allow-listed attributes.
    con = sqlite3.connect(tmp_path / "t.db")
    table = con.execute("SELECT * FROM audit_events ORDER BY id").fetchall()
    sf_rows = [json.loads(r[4]) for r in table if r[2] == "sf_token_exchange"]
    con.close()
    assert found({"audit": json.dumps(table, default=str)}) == {}
    assert [r["app.token_outcome"] for r in sf_rows] == ["issued", "refused", "unavailable"]
    assert all(set(r) <= {"app.sf_flow", "app.sf_mode", "app.token_outcome", "app.duration_ms", "error.type"} for r in sf_rows)
    # Control: the same detector does see a canary when one is logged.
    logging.getLogger("goal_coach.control").warning("leak %s", sorted(tokens)[0])
    assert found({"logs": "\n".join(r.getMessage() for r in caplog.records)}) == {"logs": 1}
    assert "noor" not in text["spans"]  # nor the person's id


def parse_qs_one(form: str, name: str) -> str:
    from urllib.parse import parse_qs

    return parse_qs(form)[name][0]


# -- SuccessFactors IAS exchanges (Track 1): the user's IAS token, the client assertion, the exchanged
# access token and the private key are canaries --


def test_ias_token_exchange_leaks_no_token_assertion_or_key(tmp_path, caplog, capfd):
    """The person's IAS token, the private-key-JWT client assertion, the exchanged access token and the
    private key (its PEM, its body and its DER, in base64) never reach a log, a span, stdout or stderr: on
    success, on a refusal whose body echoes the whole request, and on a transport error whose message
    carries it. The exchange's span, and its audit row, carry only flow, outcome, duration and the error
    class."""
    caplog.set_level(logging.DEBUG)
    with TestClient(create_app(Settings(db_url=f"sqlite:///{tmp_path}/t.db", dist_dir=None, scripted_delay=False))):
        _ias_exchanges(tmp_path, caplog, capfd)


def _ias_exchanges(tmp_path, caplog, capfd):
    from app.connectors.successfactors.ias_exchange import IasClient
    from app.connectors.successfactors.provider import IasPrincipalPropagationProvider, SfSession, TokenCache
    from app.sfpoc import fakes
    from cryptography.hazmat.primitives import serialization

    spans, _ = _on()
    world = fakes.make_world()
    ias = IasClient(fakes.IAS_URL, fakes.CLIENT_ID, world.key, fakes.DEPENDENCY)
    seen: list[httpx.Request] = []
    user_tokens: list[str] = []

    def source(session: SfSession) -> str:
        user_tokens.append(world.ias.id_token_for(fakes.SUBJECT, fakes.CLIENT_ID))
        return user_tokens[-1]

    def recording(inner):
        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return inner(request)

        return handler

    def refuse(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(400, json={"error": "invalid_grant", "error_description": request.content.decode()}, request=request)

    def drop(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        raise httpx.ConnectError(f"cannot reach {request.content.decode()}")

    for handler, ok in ((recording(world.ias), True), (refuse, False), (drop, False)):
        provider = IasPrincipalPropagationProvider(httpx.Client(transport=httpx.MockTransport(handler)), ias, source, TokenCache())
        session = SfSession("noor", "s", 4e9)
        if ok:
            access_token = provider.get_token(session)
        else:
            with pytest.raises(Exception):
                provider.get_token(session)

    pem = world.pem().decode()
    der = world.key.private_bytes(serialization.Encoding.DER, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    import base64

    canaries = {access_token, *user_tokens, pem, "".join(pem.splitlines()[1:-1]), pem.splitlines()[1], base64.b64encode(der).decode()}
    client_assertions = [parse_qs_one_all(r.content.decode())["client_assertion"] for r in seen]
    canaries |= set(client_assertions)
    # Really in play: one request per case, each with its own user token and client assertion.
    assert len(seen) == len(user_tokens) == len(set(client_assertions)) == 3 and all(len(c) > 20 for c in canaries)

    finished = spans.get_finished_spans()
    exchanges = [s for s in finished if s.name == "sf.token_exchange"]
    assert [dict(s.attributes).get("app.token_outcome") for s in exchanges] == ["issued", "refused", "unavailable"]
    allow = allowlist.load()
    for s in exchanges:
        assert allow.span_violation(s.name, dict(s.attributes)) is None
        assert set(s.attributes) <= {"app.sf_flow", "app.sf_mode", "app.token_outcome", "app.duration_ms", "error.type"} and not s.events and not s.status.description
        assert s.attributes["app.sf_flow"] == "ias" and s.attributes["app.sf_mode"] == "live"
    assert [s.attributes.get("error.type") for s in exchanges] == [None, "ConnectorError", "Unavailable"]
    captured = capfd.readouterr()
    text = {
        "spans": "\n".join(s.to_json() for s in finished),
        "logs": "\n".join(logging.Formatter("%(name)s %(levelname)s %(message)s").format(r) for r in caplog.records),
        "stdout": captured.out,
        "stderr": captured.err,
    }

    def found(streams: dict[str, str]) -> dict[str, int]:
        return {name: sum(c in body for c in canaries) for name, body in streams.items() if any(c in body for c in canaries)}

    assert found(text) == {}
    # The audit table is a fourth store: no canary in any column, and the three exchanges are rows.
    con = sqlite3.connect(tmp_path / "t.db")
    table = con.execute("SELECT * FROM audit_events ORDER BY id").fetchall()
    con.close()
    rows = [json.loads(r[4]) for r in table if r[2] == "sf_token_exchange"]
    assert found({"audit": json.dumps(table, default=str)}) == {}
    assert [r["app.token_outcome"] for r in rows] == ["issued", "refused", "unavailable"] and {r["app.sf_flow"] for r in rows} == {"ias"} and {r["app.sf_mode"] for r in rows} == {"live"}
    assert all(set(r) <= {"app.sf_flow", "app.sf_mode", "app.token_outcome", "app.duration_ms", "error.type"} for r in rows)
    # Control: the same detector does see a canary when one is logged.
    logging.getLogger("goal_coach.control").warning("leak %s", access_token)
    assert found({"logs": "\n".join(r.getMessage() for r in caplog.records)}) == {"logs": 1}
    assert "noor" not in text["spans"]  # nor the person's id


def parse_qs_one_all(form: str) -> dict[str, str]:
    from urllib.parse import parse_qs

    return {k: v[0] for k, v in parse_qs(form).items()}
