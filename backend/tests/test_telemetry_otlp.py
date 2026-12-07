"""OTLP export to Langfuse (phase 2): how it is configured, and that it can never hurt a coach turn.

- configuration: endpoint, Basic auth header, ingestion version, HTTP/protobuf and never gRPC, keys
  from env or from *_FILE paths, bad settings refused without echoing a value;
- a dead, slow or erroring endpoint: every turn still answers 200 at the same speed, shutdown is
  bounded, and what the exporters log is cut down to a class name (no URL, no key, no response body);
- the secret canaries in a full conversation live in test_telemetry.py (the otlp parametrization).
"""

from __future__ import annotations

import base64
import logging
import re
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import telemetry
from app.settings import Settings
from app.telemetry import otlp
from app.web import create_app

from conftest import H
from fake_otlp import FakeOtlp, closed_port

PK, SK = "pk-lf-testpublic", "sk-lf-testsecret"
BASIC = "Basic " + base64.b64encode(f"{PK}:{SK}".encode()).decode()
ENV = {"LANGFUSE_HOST": "http://localhost:3000", "LANGFUSE_PUBLIC_KEY": PK, "LANGFUSE_SECRET_KEY": SK}


# -- configuration -----------------------------------------------------------------------------


def test_the_endpoint_and_headers_are_built_for_langfuse():
    cfg = otlp.config_from_env(ENV)
    assert cfg.endpoint == "http://localhost:3000/api/public/otel/v1/traces"
    assert dict(cfg.headers) == {"Authorization": BASIC, "x-langfuse-ingestion-version": "4"}
    assert PK not in repr(cfg) and SK not in repr(cfg) and BASIC not in repr(cfg) and "Basic" not in repr(cfg)
    assert otlp.config_from_env({**ENV, "LANGFUSE_HOST": "https://langfuse.example.com/lf/"}).endpoint == "https://langfuse.example.com/lf/api/public/otel/v1/traces"
    assert otlp.config_from_env({k: v for k, v in ENV.items() if k != "LANGFUSE_HOST"}).endpoint.startswith("http://localhost:3000/")


def test_the_keys_can_come_from_files_and_a_trailing_newline_is_ignored(tmp_path):
    (tmp_path / "pk").write_text(PK + "\n")
    (tmp_path / "sk").write_text(f"  {SK}\r\n")
    env = {"LANGFUSE_PUBLIC_KEY_FILE": str(tmp_path / "pk"), "LANGFUSE_SECRET_KEY_FILE": str(tmp_path / "sk")}
    assert dict(otlp.config_from_env(env).headers)["Authorization"] == BASIC
    # One key from a file, the other from the environment.
    assert dict(otlp.config_from_env({**env, "LANGFUSE_SECRET_KEY_FILE": "", "LANGFUSE_SECRET_KEY": SK}).headers)["Authorization"] == BASIC


@pytest.mark.parametrize(
    ("change", "words"),
    [
        ({"LANGFUSE_PUBLIC_KEY": ""}, "LANGFUSE_PUBLIC_KEY or LANGFUSE_PUBLIC_KEY_FILE is required"),
        ({"LANGFUSE_SECRET_KEY": "  "}, "LANGFUSE_SECRET_KEY or LANGFUSE_SECRET_KEY_FILE is required"),
        ({"LANGFUSE_SECRET_KEY_FILE": "/no/such/file"}, "not both"),
        ({"LANGFUSE_SECRET_KEY": "", "LANGFUSE_SECRET_KEY_FILE": "/no/such/file"}, "LANGFUSE_SECRET_KEY_FILE can't be read"),
        ({"LANGFUSE_SECRET_KEY": "sk with space\r\nX-Evil: 1"}, "not a valid Langfuse key"),
        ({"LANGFUSE_HOST": "ftp://localhost"}, "http(s) URL"),
        ({"LANGFUSE_HOST": "http://user:hunter2@localhost:3000"}, "without credentials"),
        ({"LANGFUSE_HOST": "http://langfuse.example.com"}, "https unless it is localhost"),
    ],
)
def test_bad_settings_are_refused_without_echoing_a_value(change, words):
    env = {**ENV, **change}
    with pytest.raises(telemetry.TelemetryConfigError, match=re.escape(words)) as e:
        otlp.config_from_env(env)
    for value in [*change.values(), PK, SK]:
        if value and len(value) > 3:
            assert value not in str(e.value)


def test_the_exporter_is_http_protobuf_and_grpc_is_never_loaded():
    exporter = otlp.build_exporter(otlp.config_from_env(ENV))
    assert type(exporter).__module__.startswith("opentelemetry.exporter.otlp.proto.http")
    assert exporter._endpoint == "http://localhost:3000/api/public/otel/v1/traces"
    assert not [m for m in sys.modules if m.startswith("opentelemetry.exporter.otlp.proto.grpc")]
    reqs = (Path(__file__).resolve().parents[1] / "requirements.txt").read_text()
    lines = [ln for ln in reqs.splitlines() if ln.strip() and not ln.lstrip().startswith("#")]
    assert any(ln.startswith("opentelemetry-exporter-otlp-proto-http==") for ln in lines) and not [ln for ln in lines if "grpc" in ln.lower()]
    exporter.shutdown()


def test_otlp_without_keys_refuses_to_start_and_leaves_telemetry_off(monkeypatch):
    with pytest.raises(telemetry.TelemetryConfigError, match="LANGFUSE_PUBLIC_KEY"):
        telemetry.init("otlp", env={})
    assert not telemetry.enabled()


def test_the_otlp_environment_variables_are_not_consulted(monkeypatch):
    """The endpoint and headers come from LANGFUSE_* only: a stray OTEL_EXPORTER_OTLP_* can't redirect spans."""
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "https://elsewhere.example.com")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", "https://elsewhere.example.com/v1/traces")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_HEADERS", "authorization=stolen")
    exporter = otlp.build_exporter(otlp.config_from_env(ENV))
    assert exporter._endpoint == "http://localhost:3000/api/public/otel/v1/traces"
    assert exporter._client._headers["authorization"] == BASIC
    exporter.shutdown()


def test_the_batch_processor_sits_behind_the_allow_list_filter(monkeypatch):
    from opentelemetry.sdk.trace.export import BatchSpanProcessor

    telemetry.init("otlp", env=ENV)
    (processor,) = telemetry._state.processors
    assert type(processor).__name__ == "AllowListProcessor" and isinstance(processor.inner, BatchSpanProcessor)
    assert logging.getLogger("opentelemetry.exporter.otlp.proto.http.trace_exporter").level == logging.WARNING


# -- export can never hurt a coach turn ----------------------------------------------------------


def run_turns(tmp_path, monkeypatch, host, n=12, cap=None):
    """Scripted coach turns (no model) with otlp on; the longest turn, the statuses, the shutdown time."""
    monkeypatch.setenv("TELEMETRY_EXPORTER", "otlp")
    for k, v in {**ENV, "LANGFUSE_HOST": host}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(telemetry, "SCHEDULE_DELAY_MS", 50)  # export attempts overlap the turns
    monkeypatch.setattr(telemetry, "EXPORT_TIMEOUT_S", 1)
    monkeypatch.setattr(otlp, "EXPORT_TIMEOUT_S", 1)
    monkeypatch.setattr(telemetry, "FLUSH_TIMEOUT_MS", 1000)
    app = create_app(Settings(db_url=f"sqlite:///{tmp_path}/t.db", dist_dir=None, scripted_delay=False))
    longest, statuses = 0.0, []
    with TestClient(app) as c:
        sid = c.post("/api/coach/sessions", headers=H("noor")).json()["session"]["id"]
        for i in range(n):
            started = time.perf_counter()
            r = c.post(f"/api/coach/sessions/{sid}/events", headers=H("noor"), json={"event": {"type": "start" if i == 0 else "choose", "optionId": "project"} if i else {"type": "start"}, "pace": "reduced"})
            longest = max(longest, time.perf_counter() - started)
            statuses.append(r.status_code)
            time.sleep(0.06)
        left = time.perf_counter()
    return longest, statuses, time.perf_counter() - left


def baseline(tmp_path, monkeypatch):
    monkeypatch.setenv("TELEMETRY_EXPORTER", "none")
    app = create_app(Settings(db_url=f"sqlite:///{tmp_path}/b.db", dist_dir=None, scripted_delay=False))
    with TestClient(app) as c:
        sid = c.post("/api/coach/sessions", headers=H("noor")).json()["session"]["id"]
        for i in range(3):
            c.post(f"/api/coach/sessions/{sid}/events", headers=H("noor"), json={"event": {"type": "start"}, "pace": "reduced"})


@pytest.mark.parametrize("mode", ["unreachable", "slow", "erroring"])
def test_a_dead_slow_or_failing_endpoint_never_slows_or_fails_a_turn(mode, tmp_path, monkeypatch, caplog, capfd):
    caplog.set_level(logging.DEBUG)
    secret_body = b"CANARYbody-" + PK.encode() + SK.encode() + BASIC.encode()
    server = None
    if mode == "unreachable":
        host = f"http://127.0.0.1:{closed_port()}"
    elif mode == "slow":
        server = FakeOtlp(delay=4.0)
        host = server.host
    else:
        server = FakeOtlp(status=401, body=secret_body)
        host = server.host
    longest, statuses, shutdown_s = run_turns(tmp_path, monkeypatch, host)
    assert statuses == [200] * len(statuses)
    assert longest < 0.5, f"a turn took {longest:.2f}s with a {mode} endpoint"  # the scripted turn itself takes milliseconds
    assert shutdown_s < 6, f"shutdown took {shutdown_s:.1f}s"  # bounded by the flush and export timeouts
    if server:
        assert server.requests, "export was really attempted"
        server.close()
    # Whatever was logged is a class name or a fixed message: no URL, key, header or response body.
    text = "\n".join(f"{r.name} {r.getMessage()}" for r in caplog.records if r.name.startswith(("opentelemetry", "urllib3", "requests"))) + capfd.readouterr().err
    for needle in (PK, SK, BASIC, base64.b64encode(f"{PK}:{SK}".encode()).decode(), "CANARYbody", "127.0.0.1", "api/public", "Authorization"):
        assert needle not in text, needle
    assert not [r for r in caplog.records if r.name.startswith("opentelemetry") and r.levelno < logging.WARNING]
    assert not [r for r in caplog.records if r.exc_info and r.name.startswith(("opentelemetry", "urllib3"))]
    assert telemetry.enabled() is False


def test_a_healthy_endpoint_gets_the_spans_with_the_right_headers(tmp_path, monkeypatch):
    server = FakeOtlp()
    longest, statuses, _ = run_turns(tmp_path, monkeypatch, server.host, n=6)
    assert statuses == [200] * 6
    assert server.span_names().count("coach.turn") == 6
    for r in server.requests:
        h = r["headers"]
        assert r["path"] == "/api/public/otel/v1/traces"
        assert h["authorization"] == BASIC and h["x-langfuse-ingestion-version"] == "4"
        assert h["content-type"] == "application/x-protobuf"
    server.close()


def test_export_log_records_are_cut_to_a_class_name():
    record = logging.LogRecord("opentelemetry.exporter.x", logging.ERROR, __file__, 1, "Failed to export spans batch code: %s, reason: %s", (401, "Basic abc http://h/p"), None)
    otlp.ClassNameOnly().filter(record)
    assert record.getMessage() == "telemetry export problem: no exception"
    try:
        raise ConnectionError("http://host/path?key=abc")
    except ConnectionError as e:
        record = logging.LogRecord("urllib3.x", logging.WARNING, __file__, 1, "Retrying after %s", (e,), (type(e), e, e.__traceback__))
    otlp.ClassNameOnly().filter(record)
    assert record.getMessage() == "telemetry export problem: ConnectionError" and record.exc_info is None


def test_a_logger_created_after_init_is_covered_on_the_handler_path(monkeypatch, caplog, capfd):
    """opentelemetry.exporter.late, urllib3.late and requests.late don't exist at init, so they get no level and no
    logger filter; the guard on the root handlers still drops their debug lines and cuts the rest."""
    canary = "CANARYlate-9d41"
    stderr = logging.StreamHandler(sys.stderr)  # a real stream handler on the root logger, like a basicConfig'd app
    logging.getLogger().addHandler(stderr)
    caplog.set_level(logging.DEBUG)
    try:
        telemetry.init("otlp", env=ENV)  # handlers exist now: caplog's and ours
        names = ("opentelemetry.exporter.late", "urllib3.late", "requests.late")
        assert not any(n in logging.root.manager.loggerDict for n in names)
        other = logging.getLogger("goal_coach.other")
        for n in names:
            late = logging.getLogger(n)
            late.setLevel(logging.NOTSET)  # inherits the root's DEBUG: only the handler guard stands in the way
            late.debug("debug %s", canary)
            late.warning("Failed to export to http://host/path with %s", canary)
            try:
                raise ValueError(canary)
            except ValueError:
                late.error("with traceback %s", canary, exc_info=True)
            late.warning("Transient error %s", ConnectionError(canary))
        other.warning("not ours %s", canary)  # a logger outside the prefixes is left alone
        assert logging.getLogger("opentelemetryx").getEffectiveLevel() == logging.DEBUG
    finally:
        logging.getLogger().removeHandler(stderr)
    captured = capfd.readouterr()
    ours = [r for r in caplog.records if r.name.startswith(("opentelemetry.exporter.late", "urllib3.late", "requests.late"))]
    text = "\n".join(r.getMessage() for r in ours) + "\n".join(f"{r.exc_text}" for r in ours)
    assert canary not in text and canary not in captured.out
    assert not any(canary in logging.Formatter().format(r) for r in ours)  # traceback included
    assert [ln for ln in captured.err.splitlines() if canary in ln] == [f"not ours {canary}"]  # only the unrelated logger's line
    assert {r.getMessage() for r in ours} == {"telemetry export problem: no exception", "telemetry export problem: ValueError", "telemetry export problem: ConnectionError"}
    assert len(ours) == 9 and all(r.levelno >= logging.WARNING for r in ours)  # three loggers x three records, no debug
    assert "telemetry export problem: ValueError" in captured.err  # the stream handler really printed the cut line
    assert [r.getMessage() for r in caplog.records if r.name == "goal_coach.other"] == [f"not ours {canary}"]
