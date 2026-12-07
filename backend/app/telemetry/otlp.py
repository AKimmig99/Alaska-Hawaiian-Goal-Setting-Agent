"""OTLP export to Langfuse (phase 2): configuration, exporter and log hygiene.

- HTTP/protobuf only, to `<LANGFUSE_HOST>/api/public/otel/v1/traces` (Langfuse doesn't take gRPC),
  with Basic auth, `base64(public_key:secret_key)`, and `x-langfuse-ingestion-version: 4`.
- The keys come from LANGFUSE_PUBLIC_KEY / LANGFUSE_SECRET_KEY or, preferred, from the files named
  by LANGFUSE_PUBLIC_KEY_FILE / LANGFUSE_SECRET_KEY_FILE (a mounted secret). Both for one key is refused (app/secret_files.py).
  A key's value, and the auth header built from it, never appear in an error, a log line or a span.
- Export runs on the BatchSpanProcessor's own thread and may fail or time out without touching a
  coach turn. Whatever the OpenTelemetry exporter or urllib3 log is cut down to a class name.
"""

from __future__ import annotations

import base64
import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from ..secret_files import SecretConfigError, read_secret
from .allowlist import TelemetryConfigError

DEFAULT_HOST = "http://localhost:3000"
TRACES_PATH = "/api/public/otel/v1/traces"
INGESTION_VERSION = "4"  # Langfuse v4.83.0 accepts up to 4; 4 makes spans show up in real time
EXPORT_TIMEOUT_S = 5  # one export, retries included: also bounds the flush at shutdown
FLUSH_TIMEOUT_MS = 5000
SCHEDULE_DELAY_MS = 2000  # how often the batch thread exports
LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
KEY_SHAPE = re.compile(r"^[A-Za-z0-9_-]{1,200}$")


@dataclass(frozen=True)
class OtlpConfig:
    endpoint: str
    headers: Mapping[str, str] = field(repr=False)  # carries the Authorization header


def _secret(env: Mapping[str, str], name: str) -> str:
    try:
        value = read_secret(env, name) or ""
    except SecretConfigError as e:
        raise TelemetryConfigError(str(e)) from None
    if not value:
        raise TelemetryConfigError(f"{name} or {name}_FILE is required for TELEMETRY_EXPORTER=otlp.")
    if not KEY_SHAPE.match(value):
        raise TelemetryConfigError(f"{name} is not a valid Langfuse key (letters, digits, - and _ only).")
    return value


def _endpoint(host: str) -> str:
    parts = urlsplit(host.strip())
    ok = parts.scheme in ("http", "https") and parts.hostname and not (parts.username or parts.password or parts.query or parts.fragment)
    if not ok:
        raise TelemetryConfigError("LANGFUSE_HOST must be an http(s) URL without credentials, query or fragment.")
    if parts.scheme == "http" and parts.hostname not in LOCAL_HOSTS:
        raise TelemetryConfigError("LANGFUSE_HOST must use https unless it is localhost (the keys travel in a header).")
    return f"{parts.scheme}://{parts.netloc}{parts.path.rstrip('/')}{TRACES_PATH}"


def config_from_env(env: Mapping[str, str]) -> OtlpConfig:
    endpoint = _endpoint(env.get("LANGFUSE_HOST") or DEFAULT_HOST)
    public, secret = _secret(env, "LANGFUSE_PUBLIC_KEY"), _secret(env, "LANGFUSE_SECRET_KEY")
    token = base64.b64encode(f"{public}:{secret}".encode()).decode()
    return OtlpConfig(endpoint, {"Authorization": f"Basic {token}", "x-langfuse-ingestion-version": INGESTION_VERSION})


def build_exporter(config: OtlpConfig):
    """The HTTP/protobuf span exporter, configured only from `config`: the OTEL_EXPORTER_OTLP_*
    variables (endpoint, headers, certificates, credential providers) are not consulted."""
    import requests
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

    return OTLPSpanExporter(endpoint=config.endpoint, headers=dict(config.headers), timeout=EXPORT_TIMEOUT_S, session=requests.Session())


class ClassNameOnly(logging.Filter):
    """Cuts a log record to the class name of its exception: the exporters' messages carry URLs,
    reasons and response text, and none of that is needed to know that an export failed. Safe to
    apply twice (a logger's filter, then a handler's): the second pass leaves the record alone."""

    def filter(self, record: logging.LogRecord) -> bool:
        if getattr(record, "telemetry_clean", False):
            return True
        args = record.args if isinstance(record.args, tuple) else ()
        exc = record.exc_info[1] if record.exc_info and record.exc_info[1] else next((a for a in args if isinstance(a, BaseException)), None)
        record.msg = f"telemetry export problem: {type(exc).__name__ if exc is not None else 'no exception'}"
        record.args = ()
        record.exc_info = record.exc_text = record.stack_info = None
        record.telemetry_clean = True
        return True


QUIET = ("opentelemetry", "urllib3", "requests")


def is_quiet(name: str) -> bool:
    return any(name == q or name.startswith(q + ".") for q in QUIET)


class HandlerGuard(logging.Filter):
    """On a handler, so it also covers loggers created after init, whose records reach the root
    handlers without passing any filter on a parent logger: records of the QUIET loggers below
    WARNING are dropped and the rest are cut to a class name, whatever their logger's own level."""

    def filter(self, record: logging.LogRecord) -> bool:
        if not is_quiet(record.name):
            return True
        return record.levelno >= logging.WARNING and _CLASS_NAME_ONLY.filter(record)


_CLASS_NAME_ONLY = ClassNameOnly()
_HANDLER_GUARD = HandlerGuard()


def quiet_loggers() -> None:
    """Pins every OpenTelemetry (and HTTP client) logger to WARNING and cuts what they say to a class
    name: the existing loggers (found after the exporter is imported, so its own are included) get the
    level and a filter, and every root handler gets the guard for the ones created later. Handlers
    added to the root logger after this call are not covered."""
    for name, lg in list(logging.root.manager.loggerDict.items()):
        if isinstance(lg, logging.Logger) and is_quiet(name):
            lg.setLevel(logging.WARNING)
            lg.addFilter(_CLASS_NAME_ONLY)
    for handler in logging.getLogger().handlers:
        handler.addFilter(_HANDLER_GUARD)
