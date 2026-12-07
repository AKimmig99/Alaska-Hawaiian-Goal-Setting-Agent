"""One HTTP stack for every connector, mock or live.

Every connector talks through an httpx.Client. In mock mode the client's transport is an
httpx.MockTransport wrapping an in-process fake of the vendor's API; live, it is the real
httpx.HTTPTransport. Request building, auth headers, paging, error parsing and retries are the
same code either way, so going live is configuration only.

`live_transport()` is the only place a real transport is built, and it refuses unless the
connector's config says live. Logs carry method, path, status and latency only: never tokens,
assertions, query values, bodies or anything from the payload.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import httpx

log = logging.getLogger("goal_coach.connectors")

Sleeper = Callable[[float], None]


def live_transport(mode: str) -> httpx.BaseTransport:
    """The real network. Only for a connector whose config resolved to live."""
    if mode != "live":
        raise RuntimeError("A real HTTP transport was requested for a connector that isn't configured live.")
    return httpx.HTTPTransport(retries=0)


def make_client(transport: httpx.BaseTransport, base_url: str, timeout_s: float, headers: dict[str, str] | None = None) -> httpx.Client:
    return httpx.Client(
        transport=transport,
        base_url=base_url,
        timeout=httpx.Timeout(timeout_s, connect=min(10.0, timeout_s)),
        headers={"Accept": "application/json", **(headers or {})},
        follow_redirects=False,
    )


def retry_after_seconds(response: httpx.Response, default: float) -> float:
    raw = response.headers.get("Retry-After")
    if raw is None:
        return default
    try:
        return max(0.0, float(raw))
    except ValueError:
        return default


@dataclass
class Call:
    connector: str
    method: str
    host: str
    path: str
    status: int | None
    ms: float
    error: str | None = None
    records: int | None = None


@dataclass
class RecordingTransport(httpx.BaseTransport):
    """Wraps any transport and records each call's method, host, path, status and latency.

    Used by `connectors:ping` to show every endpoint it reached. Records no query values, headers
    or bodies; an optional `counter` may count the records in a reply (a number, never content).
    """

    inner: httpx.BaseTransport
    connector: str
    calls: list[Call] = field(default_factory=list)
    counter: Callable[[str, httpx.Response], int | None] | None = None

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        started = time.perf_counter()
        parts = urlsplit(str(request.url))
        try:
            response = self.inner.handle_request(request)
        except Exception as e:
            self.calls.append(Call(self.connector, request.method, parts.netloc, parts.path, None, (time.perf_counter() - started) * 1000, type(e).__name__))
            raise
        ms = (time.perf_counter() - started) * 1000
        records = None
        if self.counter is not None and response.is_success:
            response.read()
            try:
                records = self.counter(parts.path, response)
            except Exception:  # a count is decoration; never let it break the call
                records = None
        self.calls.append(Call(self.connector, request.method, parts.netloc, parts.path, response.status_code, ms, records=records))
        log.debug("%s %s %s -> %s (%.0f ms)", self.connector, request.method, parts.path, response.status_code, ms)
        return response

    def close(self) -> None:
        self.inner.close()
