"""Generic server-side sessions in the shared database (table server_session): what sign-in (OIDC) uses.

The browser holds one opaque random token and nothing else. The server keeps the session as a row keyed by the
SHA-256 of the token, so a copy of the table is not a set of usable cookies, and any replica can serve any
request. A session has an absolute lifetime (from creation) and an idle lifetime (from the last request); both
are checked on every read and a session past either is deleted and treated as absent. Session ids are never
reused: signing in makes a new session and deletes the one the request came with (a fixed id can't be carried
across the login), and signing out deletes the row, which ends the session at once on every replica.

`data` is JSON that stays on the server. A `kind` separates a sign-in in progress ("login") from a signed-in
session ("user"), so one can never be presented as the other.
"""

from __future__ import annotations

import hashlib
import json
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from sqlalchemy import delete, insert, select, update
from sqlalchemy.engine import Engine

from .db import server_session as t

TOKEN_BYTES = 32
TOUCH_EVERY = timedelta(seconds=30)  # last_seen is rewritten at most this often: one write per request would be a lot of writes


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)  # naive UTC, as every engine hands timestamps back


def digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


@dataclass(frozen=True)
class ServerSession:
    id: str  # the row's key (a digest of the cookie token): safe to hand to anything that needs "this session's id"
    kind: str
    subject: str | None
    data: dict[str, Any]
    created_at: datetime
    last_seen_at: datetime


class ServerSessions:
    def __init__(self, engine: Engine, clock: Callable[[], datetime] = utcnow) -> None:
        self.engine, self._now = engine, clock

    def create(self, kind: str, subject: str | None, data: dict[str, Any]) -> str:
        """Start a session; returns the token (the only copy: give it to the browser, keep nothing)."""
        token = secrets.token_urlsafe(TOKEN_BYTES)
        now = self._now()
        with self.engine.begin() as conn:
            conn.execute(insert(t).values(id=digest(token), kind=kind, subject=subject, data=json.dumps(data), created_at=now, last_seen_at=now))
        return token

    def get(self, token: str | None, kind: str, *, idle: timedelta, absolute: timedelta) -> ServerSession | None:
        """The live session for `token` of this `kind`, or None: unknown, the wrong kind, or past its idle or
        absolute lifetime (a session past either is deleted here)."""
        if not token:
            return None
        key, now = digest(token), self._now()
        with self.engine.begin() as conn:
            row = conn.execute(select(t).where(t.c.id == key, t.c.kind == kind)).first()
            if row is None:
                return None
            if now - row.created_at > absolute or now - row.last_seen_at > idle:
                conn.execute(delete(t).where(t.c.id == key))
                return None
            if now - row.last_seen_at > TOUCH_EVERY:
                conn.execute(update(t).where(t.c.id == key).values(last_seen_at=now))
        return ServerSession(row.id, row.kind, row.subject, json.loads(row.data), row.created_at, row.last_seen_at)

    def set_data(self, token: str, data: dict[str, Any]) -> None:
        with self.engine.begin() as conn:
            conn.execute(update(t).where(t.c.id == digest(token)).values(data=json.dumps(data)))

    def delete(self, token: str | None) -> bool:
        """End a session now, on every replica. True if there was one."""
        if not token:
            return False
        with self.engine.begin() as conn:
            return conn.execute(delete(t).where(t.c.id == digest(token))).rowcount > 0

    def purge(self, kind: str, *, idle: timedelta, absolute: timedelta) -> int:
        """Delete every session of this kind past its idle or absolute lifetime (a Job or a housekeeping call)."""
        now = self._now()
        with self.engine.begin() as conn:
            return conn.execute(delete(t).where(t.c.kind == kind, (t.c.created_at < now - absolute) | (t.c.last_seen_at < now - idle))).rowcount
