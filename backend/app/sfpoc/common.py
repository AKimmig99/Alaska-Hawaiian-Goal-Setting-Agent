"""Shared by every sf:poc command: a step's result, and error text that never carries a body."""

from __future__ import annotations

from dataclasses import dataclass

import httpx

from ..connectors.errors import ConnectorError
from ..connectors.successfactors import odata

OK, WARN, FAIL, SKIPPED = "ok", "warn", "FAIL", "skipped"


@dataclass(frozen=True)
class Step:
    name: str
    status: str
    detail: str


def sf_error(r: httpx.Response) -> str:
    """`HTTP 403, COE0001`: the status and SuccessFactors' error code, never its free text."""
    try:
        code, _ = odata.error_code(r.json())
    except ValueError:
        code = "UNKNOWN"
    return f"HTTP {r.status_code}, {code}"


def failed(e: Exception) -> str:
    if isinstance(e, ConnectorError):
        return f"{e.code}" + (f", HTTP {e.http_status}" if e.http_status else "")
    return type(e).__name__
