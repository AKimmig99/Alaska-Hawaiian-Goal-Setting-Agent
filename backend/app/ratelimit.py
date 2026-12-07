"""Per-user rate limits, counted in the shared database so they hold across replicas (not per pod).

Each request counted is a row in `rate_hit` (bucket = "<action>:<person>", time). The count is taken the way the
SuccessFactors Goal_ budget is (db.take_goal_call): record the request, rank it among the bucket's requests in the
window, refuse and un-record it when it is past the limit. Two replicas racing for the last slot can both be
refused, never both allowed. Engine-neutral: no locking statements. The limits are configuration
(Settings.rate_limit_*_per_minute); 0 turns a limit off. Only the signed-in app counts: the demo persona header
(no sign-in configured) is not rate limited.
"""

from __future__ import annotations

import random
import time
from collections.abc import Callable

from sqlalchemy import delete, insert, select
from sqlalchemy.engine import Engine

from .db import rate_hit as t

WINDOW_S = 60.0


class RateLimiter:
    def __init__(self, engine: Engine, limits: dict[str, int], clock: Callable[[], float] = time.time) -> None:
        self.engine, self.limits, self._clock = engine, limits, clock

    def check(self, action: str, person: str) -> float | None:
        """None when the request is allowed; otherwise the seconds until a slot frees."""
        limit = self.limits.get(action, 0)
        if limit <= 0:
            return None
        now, bucket = self._clock(), f"{action}:{person}"
        with self.engine.begin() as conn:
            conn.execute(delete(t).where(t.c.bucket == bucket, t.c.at <= now - WINDOW_S))
            mine = conn.execute(insert(t).values(bucket=bucket, at=now)).inserted_primary_key[0]
            if random.random() < 0.02:  # buckets of people who stopped coming are swept now and then
                conn.execute(delete(t).where(t.c.at <= now - WINDOW_S))
        with self.engine.begin() as conn:
            window = conn.execute(select(t.c.id, t.c.at).where(t.c.bucket == bucket, t.c.at > now - WINDOW_S).order_by(t.c.id)).all()
            rank = next((i for i, row in enumerate(window) if row.id == mine), limit)
            if rank < limit:
                return None
            conn.execute(delete(t).where(t.c.id == mine))
            return max(1.0, WINDOW_S - (now - min(row.at for row in window)))
