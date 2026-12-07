"""Housekeeping Job: deletes what has expired. Run it on a schedule (a CronJob, hourly is plenty), same image and
settings as the web app:

    python -m app.housekeeping

- `coach_session`: rows idle for GOAL_COACH_SESSION_TTL_HOURS (default 24), whose state is the transcript and answers. The
  web app also deletes them opportunistically whenever a session starts, and blanks a session's text as soon as its
  draft is saved or discarded; this Job is the guarantee when traffic is low.
- `rate_hit`: rate-limit counters older than their one-minute window.
- `server_session`: sign-in sessions past their idle or absolute lifetime and abandoned sign-ins (GOAL_COACH_SESSION_IDLE_MINUTES,
  GOAL_COACH_SESSION_ABSOLUTE_HOURS, defaults 30 minutes and 8 hours; a sign-in in progress lasts 10 minutes).

Prints counts only. Never touches the audit log (retention is Data Privacy's decision).
"""

from __future__ import annotations

import os
import sys
import time
from datetime import timedelta

from .coach.sessions import SessionStore
from sqlalchemy import delete

from .db import open_engine, rate_hit
from .server_sessions import ServerSessions
from .settings import Settings

LOGIN_LIFETIME = timedelta(minutes=10)


def run(engine, settings: Settings, env=os.environ, clock=None) -> dict[str, int]:
    idle = timedelta(minutes=float(env.get("GOAL_COACH_SESSION_IDLE_MINUTES") or 30))
    absolute = timedelta(hours=float(env.get("GOAL_COACH_SESSION_ABSOLUTE_HOURS") or 8))
    sessions = ServerSessions(engine, clock) if clock else ServerSessions(engine)
    with engine.begin() as conn:
        hits = conn.execute(delete(rate_hit).where(rate_hit.c.at <= time.time() - 60)).rowcount
    return {
        "rate_hit": hits,
        "coach_session": SessionStore(engine, timedelta(hours=settings.coach_session_ttl_hours)).purge(),
        "server_session_login": sessions.purge("login", idle=LOGIN_LIFETIME, absolute=LOGIN_LIFETIME),
        "server_session_user": sessions.purge("user", idle=idle, absolute=absolute),
    }


def main() -> int:
    settings = Settings()
    engine = open_engine(settings.db_url, auto_migrate=settings.auto_migrate)
    try:
        print(" ".join(f"{k}={v}" for k, v in run(engine, settings).items()))
        return 0
    except Exception as e:  # noqa: BLE001
        print(f"housekeeping failed: {type(e).__name__}", file=sys.stderr)
        return 1
    finally:
        engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
