"""The runtime kill switch (Alaska standard §2.13, G-27): one database row, `coach_mode` = live | scripted | coach_off | off.

- **Read per request, through a short cache** (Settings.coach_mode_cache_seconds, 15 to 30 s in production), so
  every replica follows a flip within that window with no restart and no redeploy. It is not a ConfigMap.
- **Fail-safe.** If the row can't be read (the database is down, the value isn't one of the three), the answer is
  `scripted`: never `live`. A failed read is cached for a few seconds so a sick database isn't hammered.
- **No row** means "follow GOAL_COACH_MODE", the startup setting, so a fresh install behaves as it always did until an
  operator flips the switch for the first time.
- `live` is only ever *permitted* here: the model is reached only when GOAL_COACH_MODE=live also configured it
  (effective_mode). A row can turn things down, never up past the configuration.
- `coach_off` (the admin's switch): nobody can use the coach and no model call is possible; goals, drafts and the team
  views keep working. Coach routes answer 503 (api/maintenance.py: coach_available) and the live model client refuses
  every call (coach/live: the gate built in web.py), so a route that forgot the dependency still can't reach the model.
- `off` (the operator's switch): every data route answers 503 with a maintenance message and makes no SuccessFactors or
  model calls (api/routes.py).
- It is flipped by `python -m app.coach_mode` (a Job, any mode) or by an admin (api/admin.py: live, scripted, coach_off;
  never `off` and never while `off` is set). Both write an audit event in the same transaction.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.engine import Connection, Engine

from .db import coach_control as t
from .dialects import dialect_for

log = logging.getLogger("goal_coach.killswitch")
MODES = ("live", "scripted", "coach_off", "off")
ADMIN_MODES = ("live", "scripted", "coach_off")  # what the admin endpoint may set; `off` is the operator's alone
FAILED_READ_CACHE_S = 5.0


COACH_DOWN = ("coach_off", "off")  # the modes in which nobody can use the coach and no model call is made


def effective_mode(stored: str, configured: str) -> str:
    """live | scripted | coach_off | off. `stored` is the switch, `configured` the startup GOAL_COACH_MODE (live only
    if the model was configured at all)."""
    if stored in COACH_DOWN:
        return stored
    return "live" if stored == "live" and configured == "live" else "scripted"


class ModeStore:
    def __init__(self, engine: Engine, default: str, cache_seconds: float, clock: Callable[[], float] = time.monotonic) -> None:
        self.engine, self.default, self.cache_seconds, self._clock = engine, default, cache_seconds, clock
        self._cached: tuple[str, float] | None = None  # (mode, valid until)

    def current(self) -> str:
        """The switch's value: live | scripted | off. Never raises; a failed read is `scripted`."""
        now = self._clock()
        if self._cached is not None and now < self._cached[1]:
            return self._cached[0]
        try:
            with self.engine.connect() as conn:
                value = self.read(conn)
            mode, ttl = (self.default if value is None else value), self.cache_seconds
            if mode not in MODES:
                raise ValueError("unexpected coach_mode")
        except Exception as e:  # noqa: BLE001 - whatever went wrong, the answer is scripted
            log.error("coach mode read failed, serving scripted: error=%s", type(e).__name__)
            mode, ttl = "scripted", min(FAILED_READ_CACHE_S, self.cache_seconds)
        self._cached = (mode, now + ttl)
        return mode

    def read(self, conn: Connection) -> str | None:
        return conn.execute(select(t.c.mode).where(t.c.id == 1)).scalar_one_or_none()

    def read_row(self, conn: Connection) -> tuple[str | None, datetime | None]:
        """(mode, updated_at) of the row, or (None, None) when there is none. updated_at is naive UTC."""
        row = conn.execute(select(t.c.mode, t.c.updated_at).where(t.c.id == 1)).first()
        return (row.mode, row.updated_at.replace(tzinfo=None)) if row else (None, None)

    def forget(self) -> None:
        """Drop the cached value: the next current() reads the row (after a flip on this replica)."""
        self._cached = None

    def write(self, conn: Connection, mode: str) -> None:
        dialect_for(conn).upsert(conn, t, ["id"], {"id": 1, "mode": mode, "updated_at": datetime.now(timezone.utc).replace(tzinfo=None)})
