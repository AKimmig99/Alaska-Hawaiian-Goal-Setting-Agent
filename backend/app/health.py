"""Liveness and readiness, outside /api (the APIM-routed prefix). Hidden from the OpenAPI document.

/healthz: the process is up; no I/O. /readyz: one connection and `SELECT 1` on the app's database, nothing
more (it assumes no table exists). A failure is a bare 503: no exception text, no host, no URL.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text

log = logging.getLogger("goal_coach.health")
health_router = APIRouter()


@health_router.get("/healthz", include_in_schema=False)
def healthz() -> dict:
    return {"status": "ok"}


@health_router.get("/readyz", include_in_schema=False)
def readyz(request: Request):
    try:
        with request.app.state.engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception as e:  # noqa: BLE001 - any failure means not ready; the class is logged, nothing else
        log.warning("not ready: database check failed (%s)", type(e).__name__)
        return JSONResponse({"status": "unavailable"}, status_code=503)
    return {"status": "ready"}
