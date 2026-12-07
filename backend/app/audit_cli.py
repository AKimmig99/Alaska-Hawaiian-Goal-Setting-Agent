"""The audit log's only access path (no HTTP endpoint): `npm run audit:verify` and `npm run audit:export`.

  verify [--anchor LOG ...]   recompute the chain and check it against the `audit anchor` lines in the
                              platform log files given. Exit 0 verified; 1 a problem; 2 chain intact
                              but no anchor given (a cut-off tail can't be seen without one).
  export --from TS --to TS    JSON lines, one row each, oldest first. TS is ISO 8601 (UTC if no zone).

The database is GOAL_COACH_DB_URL (default: the app's). Run from backend/ by npm, so relative paths
are relative to backend/.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import inspect

from .db import make_engine
from .settings import Settings
from .telemetry import audit


def _ts(value: str) -> str:
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise SystemExit(f"not an ISO 8601 timestamp: {value}") from None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def main(argv: list[str] | None = None, out=None) -> int:
    out = out or sys.stdout
    parser = argparse.ArgumentParser(prog="audit")
    sub = parser.add_subparsers(dest="cmd", required=True)
    v = sub.add_parser("verify")
    v.add_argument("--anchor", action="append", default=[], metavar="LOG", help="a platform log file holding `audit anchor` lines (repeatable)")
    e = sub.add_parser("export")
    e.add_argument("--from", dest="start", required=True)
    e.add_argument("--to", dest="end", required=True)
    args = parser.parse_args(argv)

    engine = make_engine(Settings().db_url)  # the same login as the app (an Entra token when GOAL_COACH_DB_AUTH=entra)
    if not inspect(engine).has_table("audit_events"):
        print("audit: no audit_events table in this database", file=out)
        return 1
    if args.cmd == "export":
        for row in audit.export_rows(engine, _ts(args.start), _ts(args.end)):
            print(json.dumps(row, sort_keys=True), file=out)
        return 0

    anchors = []
    for path in args.anchor:
        try:
            anchors += audit.anchors_in(iter(Path(path).read_text(encoding="utf-8", errors="replace").splitlines()))
        except OSError:
            print(f"audit: can't read {path}", file=out)
            return 1
    report = audit.verify(engine, anchors)
    if not report.ok:
        print(f"audit chain: FAILED rows={report.rows} anchors_checked={report.anchors_checked}", file=out)
        for problem in report.problems:
            print(f"  - {problem}", file=out)
        return 1
    if not anchors:
        print(f"audit chain: intact rows={report.rows} head={report.head}", file=out)
        print("NOT ANCHORED: no `audit anchor` lines given (--anchor LOG), so a truncated tail can't be detected.", file=out)
        return 2
    print(f"audit chain: OK rows={report.rows} head={report.head} anchors_checked={report.anchors_checked}", file=out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
