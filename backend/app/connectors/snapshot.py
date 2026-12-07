"""Snapshots written by the refresh job and read by the web app.

Smartsheet and Graph are job-called: a background refresh (no person signed in) reads them and
writes a JSON snapshot; the web process only ever reads the snapshot. The snapshots live in the
database (table connector_snapshot), not on a local disk: the job runs in its own pod and the web
replicas have no shared volume, so a file written by the job would never reach them. A write is one
upsert, so a reader sees the old snapshot or the new one, never half of either.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.engine import Engine

from ..db import connector_snapshot as t
from ..dialects import dialect_for


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


class SnapshotStore:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    def write(self, name: str, payload: dict) -> None:
        values = {"name": name, "payload": json.dumps(payload, ensure_ascii=True), "updated_at": datetime.now(timezone.utc).replace(tzinfo=None)}
        with self.engine.begin() as conn:
            dialect_for(conn).upsert(conn, t, ["name"], values)

    def read(self, name: str) -> dict | None:
        with self.engine.connect() as conn:
            text = conn.execute(select(t.c.payload).where(t.c.name == name)).scalar_one_or_none()
        if text is None:
            return None
        try:
            return json.loads(text)
        except ValueError:
            return None


def is_stale(refreshed_at: str | None, max_age_days: int) -> bool:
    if not refreshed_at:
        return True
    try:
        when = datetime.fromisoformat(refreshed_at.replace("Z", "+00:00"))
    except ValueError:
        return True
    return datetime.now(timezone.utc) - when > timedelta(days=max_age_days)
