"""The append-only audit event log (EU AI Act Art 12), in the app database. Metadata only (G-12).

What it is: the logging capability now; the record of record once it is shipped to the D70
destination (the SIEM). A SQLite file goes away with its container or volume, and triggers don't
stop someone with file access. Built as if the system is high-risk under Annex III 4(b), pending
Legal.

- One definition, one call site. Event types and their attributes are defined in allowlist.yaml
  (`audit_events`). `emit()` validates one dict against it, then writes the span and the row from that
  dict, so the two stores can't drift. A turn's and a model call's rows are written by `telemetry.span`
  from the attributes the span carries.
- Append-only: nothing in the code updates or deletes a row, and database triggers reject both (created by
  the baseline migration through the dialect hook, app/dialects.py: SQLite triggers, T-SQL INSTEAD OF
  triggers on Azure SQL).
- Hash chain: each row's hash covers the row and the previous row's hash. On app_started and daily the
  head hash and row count go to the platform log (`anchor()`), and `verify()` checks the table against
  those lines. Without an anchor the chain only catches clumsy edits: a tail cut off can't be seen.
- Write semantics. session_started, draft_proposed, draft_outcome and coach_mode_changed (the kill switch) are written in the same database
  transaction as the state change they record (`transaction()`): if the row can't be written, the
  change doesn't happen. Every other event fails open, loudly: the span gets `app.audit_write_failed`,
  one content-free error line is logged, and the coach turn carries on.
- No user id. session_id is a random id: pseudonymous, not anonymous (draft_outcome=saved at time T
  joins to SuccessFactors' goal history).
- No HTTP endpoint. Access is the CLI only (app/audit_cli.py).
- Retention is a setting (Settings.audit_retention_months, at least 6, Alaska Data Privacy's to set)
  with no deletion job.
- Appends are serialised at the database by the dialect hook (db.write_txn): every transaction that may
  append starts with BEGIN IMMEDIATE on SQLite and takes sp_getapplock on Azure SQL, so the head is read
  under the lock and concurrent requests queue, across processes and replicas. A unique prev_hash makes a
  fork fail rather than pass.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import subprocess
import sys
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import func, insert, select
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import IntegrityError

from .. import telemetry
from ..db import audit_events, write_txn
from ..dialects import dialect_for

log = logging.getLogger("goal_coach.audit")

GENESIS = "0" * 64
ANCHOR_INTERVAL_S = 24 * 60 * 60
# Written with the row, never apart from the state change they record.
TRANSACTIONAL = frozenset({"session_started", "draft_proposed", "draft_outcome", "coach_mode_changed"})
ANCHOR_LINE = re.compile(r"audit anchor head=([0-9a-f]{64}) rows=(\d+)")
REPO = Path(__file__).resolve().parents[3]


class AuditError(RuntimeError):
    """An audit row that can't be written. The message never carries event attributes."""


_engine: Engine | None = None


def init(engine: Engine) -> None:
    global _engine
    _engine = engine
    if not log.hasHandlers():  # the platform log is stdout; tests and a configured root already have a handler
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(logging.Formatter("%(asctime)s %(name)s %(levelname)s %(message)s"))
        log.addHandler(handler)
    if log.level == logging.NOTSET:
        log.setLevel(logging.INFO)


def shutdown() -> None:
    global _engine
    _engine = None


def enabled() -> bool:
    return _engine is not None


# -- the chain ------------------------------------------------------------------------------------


def canonical(attrs: Mapping[str, Any]) -> str:
    return json.dumps(attrs, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def compute_hash(row_id: int, ts: str, event_type: str, session_id: str | None, attrs: str, prompt_version: str, app_version: str, prev_hash: str) -> str:
    payload = json.dumps([row_id, ts, event_type, session_id, attrs, prompt_version, app_version, prev_hash], separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(payload.encode()).hexdigest()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _append(conn: Connection, event_type: str, attrs: Mapping[str, Any], session_id: str | None) -> None:
    """The only statement that writes to audit_events. Reads the head and inserts the next row."""
    t = audit_events
    head_row = conn.execute(select(t.c.id, t.c.hash).order_by(t.c.id.desc()).limit(1)).first()
    row_id, prev = (head_row.id + 1, head_row.hash) if head_row else (1, GENESIS)
    ts, body = _now(), canonical({k: list(v) if isinstance(v, tuple) else v for k, v in attrs.items()})
    prompt_version, app_version = telemetry.prompt_version(), telemetry.SERVICE_VERSION
    conn.execute(
        insert(t).values(
            id=row_id,
            ts=ts,
            event_type=event_type,
            session_id=session_id,
            attrs=body,
            prompt_version=prompt_version,
            app_version=app_version,
            prev_hash=prev,
            hash=compute_hash(row_id, ts, event_type, session_id, body, prompt_version, app_version, prev),
        )
    )


@contextmanager
def transaction() -> Iterator[Connection | None]:
    """The database transaction a state change and its audit row share. None when the log is off."""
    if _engine is None:
        yield None
        return
    with write_txn(_engine) as conn:
        yield conn


def emit(event_type: str, attrs: Mapping[str, Any], *, handle: Any = None, conn: Connection | None = None, session_id: str | None = None) -> None:
    """The one call site. Validates `attrs` against allowlist.yaml, then writes the span and the row.

    `handle` is the host span (a turn or a model call), whose attributes are the dict: it is already on
    the span, so only the row is written. Without one, a short `audit.<event>` span carries the dict.
    A transactional event writes on `conn` (the caller's transaction) and raises if it can't, so the
    state change rolls back. Any other event never raises: it marks the span and logs the failure.
    """
    allow = telemetry.current_allowlist()
    span_name = allow.audit_events.get(event_type)
    if span_name is None:
        raise AuditError(f"unknown audit event {event_type!r}")
    if _engine is None:
        return
    violation = allow.span_violation(span_name, attrs)
    if handle is not None:
        _write(event_type, attrs, violation, handle, conn, session_id)
        return
    with telemetry.span(span_name, None if violation else attrs) as own:
        _write(event_type, attrs, violation, own, conn, session_id)


def _write(event_type: str, attrs: Mapping[str, Any], violation: str | None, span: Any, conn: Connection | None, session_id: str | None) -> None:
    assert _engine is not None
    try:
        if violation is not None:
            raise AuditError(f"attributes broke the allow-list: {violation}")
        sid = session_id or attrs.get("app.session_id")
        if conn is not None:
            _append(conn, event_type, attrs, sid)
        else:
            try:
                with write_txn(_engine) as own_conn:
                    _append(own_conn, event_type, attrs, sid)
            except IntegrityError:  # two writers took the same head: the loser re-reads it once
                with write_txn(_engine) as own_conn:
                    _append(own_conn, event_type, attrs, sid)
    except Exception as e:  # noqa: BLE001 - a pure event never raises; only the class name is logged
        if event_type in TRANSACTIONAL:
            raise
        span.set("app.audit_write_failed", True)
        log.error("audit write failed: event=%s error=%s", event_type, type(e).__name__)


# -- the anchor -----------------------------------------------------------------------------------


def head(conn: Connection) -> tuple[str, int]:
    t = audit_events
    last = conn.execute(select(t.c.hash).order_by(t.c.id.desc()).limit(1)).scalar_one_or_none()
    return (last or GENESIS), conn.execute(select(func.count()).select_from(t)).scalar_one()


def anchor() -> None:
    """The head hash and row count, to the platform log. Metadata only. Never raises."""
    if _engine is None:
        return
    try:
        with _engine.connect() as conn:
            h, n = head(conn)
        log.info("audit anchor head=%s rows=%d", h, n)
    except Exception as e:  # noqa: BLE001
        log.error("audit anchor failed: error=%s", type(e).__name__)


async def anchor_daily() -> None:
    while True:
        await asyncio.sleep(ANCHOR_INTERVAL_S)
        anchor()


def git_sha() -> str:
    """The commit the app runs: GIT_SHA from the build, else `git rev-parse`, else `unknown`."""
    candidate = (os.environ.get("GIT_SHA") or "").strip().lower()
    if not candidate:
        try:
            candidate = subprocess.run(["git", "rev-parse", "HEAD"], cwd=REPO, capture_output=True, text=True, timeout=2).stdout.strip().lower()
        except (OSError, subprocess.SubprocessError):
            candidate = ""
    return candidate if re.fullmatch(r"[0-9a-z]{7,40}", candidate) else "unknown"


def proposal_session_query(draft_id: str, engine: Engine | None = None):
    """The one query a coach save makes: the session of the draft_proposed row carrying `draft_id`.
    Engine-specific (the dialect hook): the literal event type lets the partial or filtered index
    ix_audit_events_proposal serve it, on the draft id (SQLite) or JSON_VALUE of it (Azure SQL)."""
    return dialect_for(engine or _engine).proposal_query(audit_events, draft_id)


def proposal_session(draft_id: str) -> str | None:
    """The session that proposed `draft_id`, from its draft_proposed row, or None if there is none."""
    if _engine is None:
        return None
    with _engine.connect() as conn:
        return conn.execute(proposal_session_query(draft_id)).scalar_one_or_none()


def prior_link(conn: Connection, saved_draft_id: str) -> tuple[str | None, str | None, str] | None:
    """The link the latest draft_outcome of this saved goal recorded: (draft_id, session_id, link), copied as it
    was (linked, proposed or unverified). A save or discard that sends no id uses this and never repeats the
    proposal lookup, so a weaker link is never strengthened (unverified stays unverified, proposed never
    becomes linked) and a stronger one is never weakened (linked stays linked after the session ends). Only a
    row that has an app.link counts; None if the goal never named a proposal."""
    t = audit_events
    row = conn.execute(
        select(t.c.attrs, t.c.session_id)
        .where(t.c.event_type == "draft_outcome", t.c.attrs.like(f'%"app.saved_draft_id":"{saved_draft_id}"%'), t.c.attrs.like('%"app.link"%'))
        .order_by(t.c.id.desc())
        .limit(1)
    ).first()
    if row is None:
        return None
    attrs = json.loads(row.attrs)
    return attrs.get("app.draft_id"), row.session_id, attrs["app.link"]


def record_app_started() -> None:
    emit("app_started", {"app.git_sha": git_sha()})
    anchor()


# -- verify and export (the CLI, app/audit_cli.py) --------------------------------------------------


@dataclass
class Report:
    rows: int = 0
    head: str = GENESIS
    anchors_checked: int = 0
    problems: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problems


def anchors_in(lines: Iterable[str]) -> list[tuple[str, int]]:
    return [(m.group(1), int(m.group(2))) for line in lines if (m := ANCHOR_LINE.search(line))]


def verify(engine: Engine, anchors: list[tuple[str, int]]) -> Report:
    """Recomputes the chain and checks it against the anchors. Catches an edited row (its hash no
    longer matches), a removed or inserted row (ids or prev_hash break), and a truncated tail (an
    anchor names more rows than exist, or a hash the table no longer has)."""
    report = Report()
    t = audit_events
    with engine.connect() as conn:
        rows = conn.execute(select(t).order_by(t.c.id)).mappings().all()
        for name in dialect_for(engine).audit_protection_missing(conn):
            report.problems.append(f"trigger {name} is missing")
    prev = GENESIS
    for i, r in enumerate(rows, start=1):
        if r["id"] != i:
            report.problems.append(f"row {i}: expected id {i}, found {r['id']}")
        if r["prev_hash"] != prev:
            report.problems.append(f"row {r['id']}: prev_hash does not match the row before it")
        want = compute_hash(r["id"], r["ts"], r["event_type"], r["session_id"], r["attrs"], r["prompt_version"], r["app_version"], r["prev_hash"])
        if r["hash"] != want:
            report.problems.append(f"row {r['id']}: hash does not match the row's contents (edited)")
        prev = r["hash"]
    report.rows, report.head = len(rows), (prev if rows else GENESIS)
    for want_head, count in anchors:
        report.anchors_checked += 1
        if count > len(rows):
            report.problems.append(f"truncated: an anchor names {count} rows, the table has {len(rows)}")
        elif count > 0 and rows[count - 1]["hash"] != want_head:
            report.problems.append(f"row {count} does not match the anchor's head hash")
    return report


def export_rows(engine: Engine, start: str, end: str) -> Iterator[dict[str, Any]]:
    """Rows with start <= ts <= end (both in the table's UTC format), oldest first."""
    t = audit_events
    with engine.connect() as conn:
        for r in conn.execute(select(t).where(t.c.ts >= start, t.c.ts <= end).order_by(t.c.id)).mappings():
            yield {**r, "attrs": json.loads(r["attrs"])}
