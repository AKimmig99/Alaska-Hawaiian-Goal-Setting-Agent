"""Coach sessions, in the database, keyed by an opaque id, so any web replica can serve any turn.

A session started on one replica continues on a second and finishes on a third: no sticky routing, no
per-process memory. The session is stored as JSON (codec.py) with a version number. A turn reads the
session, runs, and writes back only if the version is still the one it read: a turn that lost a race (another
tab, another replica) is refused, never merged. The transcript and answers live here, as free text in the
database, which the old in-memory store never did: a session is deleted when it has been idle for the
TTL (Settings.coach_session_ttl_hours) and on a demo reset. Retention of chat content is Alaska's to
decide (D74); the TTL is the short default until then.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Literal

from sqlalchemy import delete, insert, select, update
from sqlalchemy.engine import Connection, Engine

from .. import telemetry
from ..db import coach_session as t
from . import codec
from .personas import Persona
from .state_machine import CoachSession, create_session

SaveResult = Literal["saved", "gone", "moved"]


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)  # naive UTC, as every engine hands timestamps back


@dataclass
class _Entry:
    id: str
    persona_id: str
    session: CoachSession
    next_msg: int = 0
    # Telemetry only: a random id for this session's spans (derived from nothing) and a turn counter.
    telemetry_id: str = field(default_factory=telemetry.new_session_id)
    turns: int = 0
    version: int = 0

    def make_id(self) -> str:
        self.next_msg += 1
        return f"m{self.next_msg}"


@dataclass
class SessionStore:
    engine: Engine
    ttl: timedelta = timedelta(hours=24)

    def _live(self):
        return t.c.updated_at > utcnow() - self.ttl

    def create(self, persona: Persona, initial: CoachSession | None = None, telemetry_id: str | None = None, conn: Connection | None = None) -> tuple[str, CoachSession]:
        """Start a session. With `conn`, the row is written in the caller's transaction (the audit row of
        session_started commits or rolls back with it)."""
        sid = uuid.uuid4().hex
        session = initial if initial is not None else create_session(persona)
        now = utcnow()
        row = dict(id=sid, persona_ref=persona.id, telemetry_id=telemetry_id or telemetry.new_session_id(), state=codec.dumps(session), next_msg=0, turns=0, version=0, created_at=now, updated_at=now)
        if conn is not None:
            self._insert(conn, row, now)
        else:
            with self.engine.begin() as own:
                self._insert(own, row, now)
        return sid, session

    def _insert(self, conn: Connection, row: dict, now: datetime) -> None:
        conn.execute(delete(t).where(t.c.updated_at <= now - self.ttl))  # opportunistic purge: idle sessions go, text and all
        conn.execute(insert(t).values(**row))

    def purge(self) -> int:
        """Delete every expired session row (idle past the TTL), finished or not. Also runs, cheaply, on every session
        start; the housekeeping Job (python -m app.housekeeping) runs it when nobody is starting sessions."""
        with self.engine.begin() as conn:
            return conn.execute(delete(t).where(t.c.updated_at <= utcnow() - self.ttl)).rowcount

    def owner_of(self, telemetry_id: str) -> str | None:
        """The persona of the session with this telemetry id, or None once it is gone (a restart, a reset, the TTL)."""
        with self.engine.connect() as conn:
            return conn.execute(select(t.c.persona_ref).where(t.c.telemetry_id == telemetry_id, self._live())).scalars().first()

    def discard(self, sid: str) -> None:
        with self.engine.begin() as conn:
            conn.execute(delete(t).where(t.c.id == sid))

    def get(self, sid: str, persona_id: str) -> _Entry | None:
        with self.engine.connect() as conn:
            row = conn.execute(select(t).where(t.c.id == sid, t.c.persona_ref == persona_id, self._live())).first()
        if row is None:
            return None
        try:
            session = codec.loads(row.state)
        except codec.SessionDecodeError:
            return None  # written by other code (a deploy in between): the client starts a new session on its 404
        return _Entry(row.id, row.persona_ref, session, row.next_msg, row.telemetry_id, row.turns, row.version)

    def save(self, entry: _Entry, session: CoachSession, conn: Connection | None = None) -> SaveResult:
        """Write back a turn's result if the session is unchanged since `entry` was read. "gone": the
        session no longer exists (a reset, the TTL). "moved": another request changed it meanwhile."""
        if conn is None:
            with self.engine.begin() as own:
                return self.save(entry, session, own)
        done = conn.execute(
            update(t)
            .where(t.c.id == entry.id, t.c.version == entry.version)
            .values(state=codec.dumps(session), next_msg=entry.next_msg, turns=entry.turns, version=entry.version + 1, updated_at=utcnow())
        )
        if done.rowcount == 1:
            entry.session, entry.version = session, entry.version + 1
            return "saved"
        return "moved" if conn.execute(select(t.c.id).where(t.c.id == entry.id)).first() else "gone"

    def clear(self) -> None:
        with self.engine.begin() as conn:
            conn.execute(delete(t))
