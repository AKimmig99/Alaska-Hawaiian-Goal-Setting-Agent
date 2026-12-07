"""Brings the database schema up to date. Meant to run as a Job (or an initContainer), never on web startup:
several replicas starting together would race.

    python -m app.migrate            # upgrade to the latest revision
    python -m app.migrate current    # print the revision the database is at
    python -m app.migrate check      # exit 1 unless the database is at the latest revision

It reads the same database setting as the web app (Settings.db_url). A database that has this app's tables from before
migrations existed (created by the old `create_all`) is stamped at the baseline, then upgraded.
"""

from __future__ import annotations

import sys
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import inspect
from sqlalchemy.engine import Engine

from .dialects import dialect_for

BASELINE = "0001"
_DIR = Path(__file__).parent / "migrations"


def _config(conn) -> Config:
    cfg = Config()
    cfg.set_main_option("script_location", str(_DIR))
    cfg.attributes["connection"] = conn
    return cfg


def head_revision() -> str:
    cfg = Config()
    cfg.set_main_option("script_location", str(_DIR))
    return ScriptDirectory.from_config(cfg).get_current_head()


def current_revision(engine: Engine) -> str | None:
    with engine.connect() as conn:
        return MigrationContext.configure(conn).get_current_revision()


def is_current(engine: Engine) -> bool:
    """True when the database is at the latest revision, or ahead of this code (a rollback of the app after
    a migration ran: the newer schema is only ever additive). False when empty or behind."""
    have = current_revision(engine)
    if have is None:
        return False
    cfg = Config()
    cfg.set_main_option("script_location", str(_DIR))
    known = {r.revision for r in ScriptDirectory.from_config(cfg).walk_revisions()}
    return have == head_revision() or have not in known


def upgrade(engine: Engine) -> None:
    """Upgrade to head. Safe to run again, and safe to run twice at once (the dialect's migration lock)."""
    hook = dialect_for(engine)
    with hook.migration_engine(engine).connect() as conn:
        with hook.migration_lock(conn):
            conn.commit()
            cfg = _config(conn)
            if MigrationContext.configure(conn).get_current_revision() is None and inspect(conn).has_table("goal_draft"):
                command.stamp(cfg, BASELINE)  # tables from before migrations: the baseline matches them
                conn.commit()
            command.upgrade(cfg, "head")
            conn.commit()


def main(argv: list[str] | None = None) -> int:
    from .db import make_engine
    from .settings import Settings

    args = list(sys.argv[1:] if argv is None else argv)
    action = args[0] if args else "upgrade"
    if action not in ("upgrade", "current", "check"):
        print("usage: python -m app.migrate [upgrade|current|check]", file=sys.stderr)
        return 2
    settings = Settings()
    engine = make_engine(settings.db_url)
    try:
        if action == "current":
            print(current_revision(engine) or "(none)")
            return 0
        if action == "check":
            ok = is_current(engine)
            print("current" if ok else f"behind: at {current_revision(engine) or '(none)'}, latest is {head_revision()}")
            return 0 if ok else 1
        before = current_revision(engine)
        upgrade(engine)
        print(f"schema at {current_revision(engine)} (was {before or 'empty'})")
        return 0
    except Exception as e:  # noqa: BLE001 - a Job's log is where a failed migration is read; SQLAlchemy never prints the password
        print(f"migrate failed: {type(e).__name__}: {str(e)[:500]}", file=sys.stderr)
        return 1
    finally:
        engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
