"""The kill switch's operator CLI. Meant to run as a Job (or `kubectl exec`), never from the web process.

    python -m app.coach_mode show
    python -m app.coach_mode set <live|scripted|off> --operator <label>

`set` changes the row and writes an audit event (`coach_mode_changed`: operator label, from, to; metadata only) in the
same transaction: if the event can't be written, the flip doesn't happen. Replicas follow within the cache window
(Settings.coach_mode_cache_seconds). Runbook: README, "Kill switch".
"""

from __future__ import annotations

import argparse
import re
import sys

from . import telemetry
from .db import open_engine
from .killswitch import MODES, ModeStore
from .settings import Settings
from .telemetry import audit

OPERATOR = re.compile(r"^[A-Za-z0-9._-]{1,32}$")


def set_mode(store: ModeStore, new: str, operator: str) -> tuple[str, str]:
    """Flip the switch and audit it, atomically (the audit log must be initialised: audit.init). Returns (from, to);
    from is what the switch said, or the startup default when there was no row. Setting the value it already has
    changes nothing and writes nothing, except the first time: with no row yet, the row is created (pinning the
    value) and the event says so (from = the startup default)."""
    with audit.transaction() as conn:
        assert conn is not None
        stored = store.read(conn)
        old = stored or store.default
        if stored is None or old != new:
            store.write(conn, new)
            audit.emit("coach_mode_changed", {"app.operator": operator, "app.coach_mode_from": old, "app.coach_mode_to": new}, conn=conn)
    return old, new


def main(argv: list[str] | None = None, out=sys.stdout, err=sys.stderr) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.coach_mode")
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("show")
    setter = sub.add_parser("set")
    setter.add_argument("mode", choices=MODES)
    setter.add_argument("--operator", required=True, help="who is flipping it: a short label, letters, digits, . _ - (max 32)")
    args = parser.parse_args(argv)
    if args.action == "set" and not OPERATOR.match(args.operator):
        print("coach_mode: --operator must be 1 to 32 characters of letters, digits, '.', '_' or '-'.", file=err)
        return 2
    settings = Settings()
    telemetry.init("none", environment="local")  # the audit event needs the allow-list, not an exporter
    engine = open_engine(settings.db_url, auto_migrate=settings.auto_migrate)
    try:
        store = ModeStore(engine, settings.coach_mode, 0)
        if args.action == "show":
            with engine.connect() as conn:
                stored = store.read(conn)
            print(f"coach_mode={stored or settings.coach_mode}" + ("" if stored else " (no row: following GOAL_COACH_MODE)"), file=out)
            return 0
        audit.init(engine)
        old, new = set_mode(store, args.mode, args.operator)
        print(f"coach_mode: {old} -> {new}", file=out)
        return 0
    except Exception as e:  # noqa: BLE001
        print(f"coach_mode failed: {type(e).__name__}", file=err)
        return 1
    finally:
        audit.shutdown()
        engine.dispose()
        telemetry.shutdown()


if __name__ == "__main__":
    raise SystemExit(main())
