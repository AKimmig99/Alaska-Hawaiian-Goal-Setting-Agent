"""Telemetry that cannot carry goal content (G-12), by construction rather than by redaction.

- Off by default (TELEMETRY_EXPORTER=none): OpenTelemetry isn't even imported, and `span()` hands
  back a handle that does nothing.
- On (TELEMETRY_EXPORTER=console, or otlp to Langfuse, see otlp.py): a private `TracerProvider`, never registered globally, so any
  library using the OpenTelemetry API (the anthropic SDK, azure-core, a future dependency) stays on
  the no-op provider. Its resource is built directly and pinned; OTEL_RESOURCE_ATTRIBUTES and the
  resource detectors are ignored.
- `span()` is the only way the app makes a span. It never records exceptions and never sets a status
  description (str(exc) can echo model output); on an error it sets StatusCode.ERROR and the class
  name in `error.type`. Every attribute must pass allowlist.yaml or it is left out.
- Every exporter sits behind `export.AllowListProcessor`, which checks each finished span again and
  drops it on any violation.

No auto-instrumentation, no OpenTelemetry logs exporter, no LoggingHandler. backend/README.md
("Telemetry and G-12") says how to edit the allow-list.
"""

from __future__ import annotations

import hashlib
import os
import re
import sys
import time
import uuid
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

from .allowlist import AllowList, TelemetryConfigError, load
from .otlp import EXPORT_TIMEOUT_S, FLUSH_TIMEOUT_MS, SCHEDULE_DELAY_MS

__all__ = ["EXPORTERS", "TelemetryConfigError", "check_environment", "current_allowlist", "current_session_id", "enabled", "init", "new_session_id", "prompt_version", "session_context", "shutdown", "span"]

TRACER_NAME = "goal_coach"
SERVICE_NAME = "goal-coach"
SERVICE_VERSION = "0.1.0"
EXPORTERS = ("none", "console", "otlp")
COACH = Path(__file__).resolve().parents[1] / "coach"
PROMPT_FILES = (
    COACH / "live" / "instructions.md",
    COACH / "live" / "input.schema.json",
    COACH / "live" / "output.schema.json",
    COACH / "agent_config.yaml",
)
# Settings that would make some library put message content on spans: every variable whose name
# matches *CAPTURE*CONTENT* (any case), plus Azure's own name. Fail closed: each must be unset or
# one of SAFE_VALUES; anything else (true, SPAN_ONLY, EVENT_ONLY, a future value) refuses startup.
CONTENT_SWITCH = re.compile(r"capture.*content", re.I)
EXTRA_CONTENT_SWITCHES = ("AZURE_TRACING_GEN_AI_CONTENT_RECORDING_ENABLED",)
SAFE_VALUES = frozenset({"", "0", "false", "no", "no_content"})


@dataclass
class _State:
    provider: Any
    tracer: Any
    allow: AllowList
    processors: list = field(default_factory=list)


_state: _State | None = None


def check_environment(env: Mapping[str, str]) -> None:
    """Refuses to start while any setting could ask a library to capture message content. Names the
    variable, never its value."""
    names = sorted(n for n in env if CONTENT_SWITCH.search(n) or n in EXTRA_CONTENT_SWITCHES)
    on = [n for n in names if (env.get(n) or "").strip().lower() not in SAFE_VALUES]
    if on:
        raise TelemetryConfigError(
            f"{', '.join(on)} must be unset or one of empty, 0, false, no, NO_CONTENT: goal content may not reach telemetry (G-12)."
        )


def enabled() -> bool:
    return _state is not None


def init(exporter: str, *, environment: str = "local", env: Mapping[str, str] | None = None) -> None:
    """Starts telemetry with the named exporter. `none` does nothing at all. `otlp` reads the
    Langfuse settings from `env` (default: os.environ) and fails closed on a bad one."""
    global _state
    if exporter not in EXPORTERS:
        raise TelemetryConfigError(f"TELEMETRY_EXPORTER must be one of {', '.join(EXPORTERS)}.")
    if exporter == "none":
        return
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import ConsoleSpanExporter
    from opentelemetry.sdk.trace.sampling import ALWAYS_ON

    allow = load()
    if exporter == "otlp":  # checked before anything is started: a bad setting leaves telemetry off
        from . import otlp

        otlp_config = otlp.config_from_env(os.environ if env is None else env)
    # Built directly: Resource.create() would merge OTEL_RESOURCE_ATTRIBUTES, OTEL_SERVICE_NAME and detectors.
    resource = Resource({"service.name": SERVICE_NAME, "service.version": SERVICE_VERSION, "deployment.environment": environment})
    if allow.resource_violation(dict(resource.attributes)) is not None:
        raise TelemetryConfigError("TELEMETRY_ENVIRONMENT must be one of the deployment.environment values in allowlist.yaml.")
    provider = TracerProvider(resource=resource, sampler=ALWAYS_ON, shutdown_on_exit=False)  # never set globally
    _state = _State(provider, provider.get_tracer(TRACER_NAME), allow)
    if exporter == "otlp":
        # Batched on its own thread behind the allow-list filter: a slow or dead Langfuse costs a turn nothing.
        attach_exporter(otlp.build_exporter(otlp_config), batch=True)
        otlp.quiet_loggers()
    else:
        attach_exporter(ConsoleSpanExporter(out=sys.stdout))  # the stream of now, not of import time


def attach_exporter(exporter: Any, *, batch: bool = False) -> Any:
    """Adds an exporter behind the allow-list filter (the console one at init; tests add in-memory
    ones). `batch` queues spans for a background thread instead of exporting them inline."""
    from opentelemetry.sdk.trace.export import BatchSpanProcessor, SimpleSpanProcessor

    from .export import AllowListProcessor

    assert _state is not None, "telemetry is off"
    # The queue is bounded: when it is full new spans are dropped, never waited for.
    inner = BatchSpanProcessor(exporter, schedule_delay_millis=SCHEDULE_DELAY_MS, export_timeout_millis=EXPORT_TIMEOUT_S * 1000) if batch else SimpleSpanProcessor(exporter)
    processor = AllowListProcessor(inner, _state.allow, TRACER_NAME)
    _state.provider.add_span_processor(processor)
    _state.processors.append(processor)
    return processor


def shutdown() -> None:
    global _state
    if _state is not None:
        state, _state = _state, None  # off first: nothing new is started while the queue drains
        state.provider.force_flush(FLUSH_TIMEOUT_MS)  # bounded: a dead Langfuse delays shutdown by seconds, not forever
        state.provider.shutdown()


# The random id of the coach session the current request is serving, so a model call's span and audit
# row can carry it without the model client knowing about sessions.
session_context: ContextVar[str | None] = ContextVar("goal_coach_session_id", default=None)


def current_session_id() -> str | None:
    return session_context.get()


@lru_cache(maxsize=1)
def current_allowlist() -> AllowList:
    return load()


def new_session_id() -> str:
    """A random id for one coach session's telemetry, derived from nothing."""
    return uuid.uuid4().hex


@lru_cache(maxsize=1)
def prompt_version() -> str:
    """SHA-256 over the live coach's instructions and schemas and agent_config.yaml (ADR-001)."""
    h = hashlib.sha256()
    for path in PROMPT_FILES:
        h.update(path.name.encode() + b"\0" + path.read_bytes() + b"\0")
    return h.hexdigest()


class _NoSpan:
    def set(self, key: str, value: Any) -> None:
        pass

    def update(self, attributes: Mapping[str, Any]) -> None:
        pass

    def fail(self, exc: BaseException) -> None:
        pass


_NO_SPAN = _NoSpan()


class SpanHandle:
    """What `span()` yields: attributes go in only if allowlist.yaml allows the key and the value."""

    def __init__(self, span: Any, name: str, allow: AllowList) -> None:
        self._span = span  # None while telemetry is off: the handle then only collects, for the audit row
        self._keys = allow.spans[name]
        self._allow = allow
        self._error_set = False
        self.attrs: dict[str, Any] = {}  # exactly what the span carries; the audit row is written from this

    def set(self, key: str, value: Any) -> None:
        if isinstance(value, list):
            value = tuple(value)
        if key in self._keys and self._allow.value_ok(key, value):
            self.attrs[key] = value
            if self._span is not None:
                self._span.set_attribute(key, value)  # anything else is left out, never coerced

    def update(self, attributes: Mapping[str, Any]) -> None:
        for key, value in attributes.items():
            self.set(key, value)

    def fail(self, exc: BaseException) -> None:
        """ERROR with no description, and the exception's class name only."""
        if self._span is not None:
            from opentelemetry.trace import Status, StatusCode

            self._span.set_status(Status(StatusCode.ERROR))
        if not self._error_set:
            self._error_set = True
            names = self._allow.attributes["error.type"].enum or frozenset()
            self.set("error.type", type(exc).__name__ if type(exc).__name__ in names else "other")


def error_type_name(exc: BaseException) -> str:
    """An exception's class name if allowlist.yaml lists it, else `other`. Never its message."""
    name = type(exc).__name__
    return name if name in (current_allowlist().attributes["error.type"].enum or ()) else "other"


@contextmanager
def span(name: str, attributes: Mapping[str, Any] | None = None, *, audit: str | None = None, audit_on_error: bool = False) -> Iterator[SpanHandle | _NoSpan]:
    """The only way the app makes a span.

    `audit` names an audit event type (allowlist.yaml `audit_events`) whose row is written when the
    span ends, from the attributes the span carries, so the span and the row cannot differ. A span
    that ends in an error writes it only with `audit_on_error`. The audit log works with telemetry off.
    """
    if _state is None and audit is None:
        yield _NO_SPAN
        return
    allow = _state.allow if _state is not None else current_allowlist()
    if name not in allow.spans:
        raise TelemetryConfigError(f"span {name!r} is not in allowlist.yaml")
    started = time.perf_counter()
    failed = False

    def run(raw: Any) -> Iterator[SpanHandle]:
        nonlocal failed
        handle = SpanHandle(raw, name, allow)
        handle.update(attributes or {})
        if "app.prompt_version" in allow.spans[name]:
            handle.set("app.prompt_version", prompt_version())
        try:
            yield handle
        except GeneratorExit:
            raise
        except BaseException as e:
            failed = True
            handle.fail(e)
            raise
        finally:
            handle.set("app.duration_ms", int((time.perf_counter() - started) * 1000))
            if audit is not None and (not failed or audit_on_error):
                from . import audit as audit_log

                audit_log.emit(audit, dict(handle.attrs), handle=handle)

    if _state is None:
        yield from run(None)
        return
    with _state.tracer.start_as_current_span(name, record_exception=False, set_status_on_exception=False) as s:
        yield from run(s)
