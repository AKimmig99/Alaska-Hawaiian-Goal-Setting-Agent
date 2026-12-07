"""The app's tables (SQLAlchemy Core, engine-neutral: no JSON columns, no dialect SQL; the few engine-specific
pieces are behind app/dialects.py). The schema itself is created by the Alembic migrations in app/migrations/.

Never stored here: people or managers (personas live in code), career step, any SMART result,
score or grade, copies of filed goals, or real employee data. The one place free text lands is
coach_session (below): a coach session shared by every replica, deleted when idle.
A revision is the person's own edit of a filed goal: a goal_draft row linked to the filed goal's
opaque external ref by draft_revision. The filed goal itself is only ever read from the adapter.
sf_goal_call holds only the times of recent SuccessFactors Goal_ calls (no person, no content), so
the tenant's 50/min Goal_ budget is counted across every process that shares this database.
"""

from __future__ import annotations

import logging

from sqlalchemy import (
    CheckConstraint,
    Column,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    Table,
    Unicode,
    UnicodeText,
    UniqueConstraint,
    Uuid,
    create_engine,
    delete,
    insert,
    select,
)
from sqlalchemy.dialects import mssql
from sqlalchemy.engine import Engine, make_url

from .dialects import AUDIT_TRIGGERS, dialect_for  # noqa: F401 - AUDIT_TRIGGERS is re-exported

# Every timestamp is UTC. SQLite hands back naive datetimes, so the SQL Server type is the naive DATETIME2.
UtcDateTime = DateTime(timezone=True).with_variant(mssql.DATETIME2(), "mssql")

metadata = MetaData()

goal_draft = Table(
    "goal_draft",
    metadata,
    Column("id", Uuid, primary_key=True),
    Column("person_ref", Unicode(128), nullable=False),
    Column("plan_year", Integer, nullable=False),
    Column("plan_name", Unicode(128), nullable=False),
    Column("state", Unicode(16), nullable=False, default="draft"),
    Column("position", Integer, nullable=False),
    Column("goal_description", Unicode(500), nullable=False),
    Column("measure_of_success", Unicode(1000), nullable=False),
    Column("category", Unicode(64), nullable=True),
    Column("cr_status", Unicode(32), nullable=False),
    Column("start_date", Date, nullable=True),
    Column("due_date", Date, nullable=True),
    Column("source", Unicode(16), nullable=False),
    Column("created_at", UtcDateTime, nullable=False),
    Column("updated_at", UtcDateTime, nullable=False),
    Index("ix_goal_draft_person_year", "person_ref", "plan_year"),
)

draft_initiative = Table(
    "draft_initiative",
    metadata,
    Column("draft_id", Uuid, ForeignKey("goal_draft.id"), primary_key=True),
    Column("initiative_label", Unicode(128), primary_key=True),
    Column("position", Integer, nullable=False),
)

# Links a draft to the filed goal it revises. A separate table rather than a column on
# goal_draft: create_all adds tables to an existing database but never alters one, and a
# NOT NULL ref keeps the one-revision-per-goal constraint engine-neutral.
draft_revision = Table(
    "draft_revision",
    metadata,
    Column("draft_id", Uuid, ForeignKey("goal_draft.id"), primary_key=True),
    Column("person_ref", Unicode(128), nullable=False),
    Column("revises_goal_ref", Unicode(128), nullable=False),
    Column("created_at", UtcDateTime, nullable=False),
    UniqueConstraint("person_ref", "revises_goal_ref", name="uq_draft_revision_person_goal"),
)


# Times (epoch seconds) of SuccessFactors Goal_ calls in the last minute. Rows older than a minute
# are deleted as new calls arrive.
sf_goal_call = Table(
    "sf_goal_call",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("at", Float, nullable=False),
    Index("ix_sf_goal_call_at", "at"),
)


# The append-only audit log (EU AI Act Art 12; app/telemetry/audit.py). Metadata only (G-12): the
# attrs column holds exactly the attributes allowlist.yaml allows, as canonical JSON text so the hash
# is stable. No user id; session_id is a random id (pseudonymous, not anonymous). `ts` is UTC ISO text
# for the same reason. Each row's hash covers the row and prev_hash, so the rows form a chain; a unique
# prev_hash makes a fork impossible. SQLite triggers reject UPDATE and DELETE.
audit_events = Table(
    "audit_events",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=False),
    Column("ts", Unicode(32), nullable=False),
    Column("event_type", Unicode(32), nullable=False),
    Column("session_id", Unicode(32), nullable=True),
    Column("attrs", UnicodeText, nullable=False),
    Column("prompt_version", Unicode(64), nullable=False),
    Column("app_version", Unicode(16), nullable=False),
    Column("prev_hash", Unicode(64), nullable=False, unique=True),
    Column("hash", Unicode(64), nullable=False, unique=True),
)

# The draft-link index and the triggers that make this table append-only are engine-specific: they are
# created by the baseline migration through the dialect hook (app/dialects.py).

def take_goal_call(engine: Engine, now: float, per_minute: int) -> float | None:
    """Claim one Goal_ call in the minute window shared by every process using this database.

    None when claimed; otherwise the seconds until a slot frees. The call is recorded first, then
    ranked by id among the window's calls: only the first `per_minute` are allowed, and a refused
    call removes its row. Two processes racing for the last slot can both be refused, never both
    allowed. Engine-neutral: no locking statements.
    """
    t = sf_goal_call
    with engine.begin() as conn:
        conn.execute(delete(t).where(t.c.at <= now - 60))
        mine = conn.execute(insert(t).values(at=now)).inserted_primary_key[0]
    with engine.begin() as conn:
        window = conn.execute(select(t.c.id, t.c.at).where(t.c.at > now - 60).order_by(t.c.id)).all()
        rank = next(i for i, row in enumerate(window) if row.id == mine)
        if rank < per_minute:
            return None
        conn.execute(delete(t).where(t.c.id == mine))
        return max(0.0, 60 - (now - min(row.at for row in window)))


def write_txn(engine: Engine):
    """`engine.begin()` for a transaction that may append to the audit log. The dialect hook holds the
    append lock from the first statement to the commit (BEGIN IMMEDIATE on SQLite, sp_getapplock on Azure
    SQL), so the head is read under the lock and concurrent appends queue instead of racing for id = head + 1."""
    return dialect_for(engine).begin_write(engine)


def make_engine(url: str, *, auth: str | None = None, credential=None) -> Engine:
    """An engine on `url`. Creates no schema: the schema comes from the migrations (app/migrate.py, run as a
    Job), or from `open_engine(..., auto_migrate=True)` on a developer's machine and in tests.

    `auth` is GOAL_COACH_DB_AUTH (default: read from the environment): `entra` logs in with the workload identity's token, with no
    password anywhere (app/db_auth.py). `credential` is for tests."""
    import os

    from . import db_auth

    mode = auth or db_auth.auth_mode(os.environ)
    parsed = db_auth.prepare(url, mode)
    kwargs = {"pool_pre_ping": True, "pool_recycle": db_auth.POOL_RECYCLE_S} if parsed.get_backend_name() != "sqlite" else {}
    engine = create_engine(parsed, **kwargs)
    dialect_for(engine).configure_engine(engine)
    if mode == "entra":
        db_auth.configure_entra(engine, credential)
    return engine


def check_audit_denied(engine: Engine, app_env: str) -> None:
    """Startup self-check of the append-only audit table (Azure SQL): the app's own login must be DENIED UPDATE and DELETE on audit_events
    (deploy/scratch terraform `db_post_migration_sql`). If it can run either, production refuses to start and nonprod logs an error; local,
    demo and engines with no permission model (SQLite) skip it. The triggers refuse the statements regardless: this catches a missing DENY
    (and an over-privileged login) before it matters."""
    if app_env in ("local", "demo"):
        return
    with engine.connect() as conn:
        allowed = dialect_for(conn).audit_rewrite_permissions(conn)
    if not allowed:
        return
    message = f"this database login may {' and '.join(allowed)} rows in audit_events: it must be DENIED both (the audit log is append-only)"
    if app_env == "production":
        engine.dispose()
        raise RuntimeError(f"Refusing to start: {message}.")
    logging.getLogger("goal_coach.audit").error("audit_events permission check failed: %s", message)


def env_engine(env, *, url: str | None = None) -> Engine:
    """open_engine from an environment mapping (the jobs take theirs as an argument): the database URL,
    and GOAL_COACH_AUTO_MIGRATE."""
    from .settings import Settings

    return open_engine(
        url or (env.get("GOAL_COACH_DB_URL") or "").strip() or Settings().db_url,
        auto_migrate=(env.get("GOAL_COACH_AUTO_MIGRATE") or "").strip() == "1",
    )


def open_engine(url: str, *, auto_migrate: bool = False) -> Engine:
    """make_engine, and with `auto_migrate` (local development and tests only) bring the schema up to
    date first. Without it the schema must already be there: a Job ran `python -m app.migrate`."""
    engine = make_engine(url)
    if auto_migrate:
        from .migrate import upgrade

        upgrade(engine)
    return engine


# The role contexts (app/rolecontext/store.py): one row per job-description title, written by the refresh
# job, read by the web session. Cleaned section text only (plain text, allow-listed sections); a rejected
# or ambiguous file keeps its status and a reason category, never the text. No person data.
role_contexts = Table(
    "role_contexts",
    metadata,
    Column("normalised_title", Unicode(256), primary_key=True),
    Column("display_title", Unicode(256), nullable=False),
    Column("source_item_id", Unicode(256), nullable=False),
    Column("source_etag", Unicode(256), nullable=False),
    Column("source_modified", Unicode(40), nullable=True),
    Column("status", Unicode(16), nullable=False),
    Column("reason", Unicode(32), nullable=True),
    Column("section_summary", UnicodeText, nullable=True),
    Column("section_responsibilities", UnicodeText, nullable=True),
    Column("section_skills", UnicodeText, nullable=True),
    Column("fetched_at", Unicode(40), nullable=False),
)


# Coach sessions, shared by every web replica (app/coach/sessions.py). `state` is the session as JSON: the
# transcript, the answers so far, the proposal, and the role context captured at start, so it holds goal text
# and the coach's words and is deleted when the session has been idle for the TTL (Settings.coach_session_ttl_hours).
# Chosen over sticky routing so that any of three or more replicas can serve any turn. `version` makes a turn's
# write-back conditional: a turn that lost a race (another tab, another replica) is refused, never merged.
# `telemetry_id` is the random id on this session's spans and audit rows; it is indexed so a save can ask who
# owns it. `persona_ref` is the opaque person id the session belongs to.
coach_session = Table(
    "coach_session",
    metadata,
    Column("id", Unicode(32), primary_key=True),
    Column("persona_ref", Unicode(128), nullable=False),
    Column("telemetry_id", Unicode(32), nullable=False),
    Column("state", UnicodeText, nullable=False),
    Column("next_msg", Integer, nullable=False),
    Column("turns", Integer, nullable=False),
    Column("version", Integer, nullable=False),
    Column("created_at", UtcDateTime, nullable=False),
    Column("updated_at", UtcDateTime, nullable=False),
    Index("ix_coach_session_telemetry", "telemetry_id"),
    Index("ix_coach_session_updated", "updated_at"),
)

BLANK_SESSION = "{}"  # what a finished session's state becomes: no text, and not a session the codec accepts


def blank_coach_session(conn, telemetry_id: str) -> None:
    """A coach session has done its job (its draft was saved or discarded): drop its free text now, in the caller's
    transaction, not at the idle TTL. The row stays, empty and no longer a usable session, so the audit link
    (`SessionStore.owner_of`) still says whose session proposed the draft, until the purge deletes the row."""
    conn.execute(coach_session.update().where(coach_session.c.telemetry_id == telemetry_id).values(state=BLANK_SESSION))


# The Smartsheet and Graph snapshots the refresh job writes and every web replica reads (app/connectors/snapshot.py).
# One row per source, replaced whole by an upsert. Metadata and unit-level goals only (CON15/CON18): never a person.
connector_snapshot = Table(
    "connector_snapshot",
    metadata,
    Column("name", Unicode(32), primary_key=True),
    Column("payload", UnicodeText, nullable=False),
    Column("updated_at", UtcDateTime, nullable=False),
)

# Generic server-side sessions (app/server_sessions.py): an opaque random token in a cookie, this row on the
# server. `id` is the SHA-256 of the token, so a copy of this table is not a set of usable cookies. `kind` tells
# a sign-in in progress from a signed-in session. `data` is JSON that never reaches the browser.
server_session = Table(
    "server_session",
    metadata,
    Column("id", Unicode(64), primary_key=True),
    Column("kind", Unicode(16), nullable=False),
    Column("subject", Unicode(128), nullable=True),
    Column("data", UnicodeText, nullable=False),
    Column("created_at", UtcDateTime, nullable=False),
    Column("last_seen_at", UtcDateTime, nullable=False),
    Index("ix_server_session_last_seen", "last_seen_at"),
    Index("ix_server_session_subject", "subject"),
)


# The kill switch (app/killswitch.py): at most one row, `mode` = live | scripted | coach_off | off. Read per request
# through a 15-30 s cache; written only by the operator CLI (python -m app.coach_mode) and the admin endpoint
# (api/admin.py), each of which writes its audit event in the same transaction. No row means "follow GOAL_COACH_MODE". Deliberately a table and not a ConfigMap (a flip must
# not need a redeploy) and the one settings-like table LLD-05 says not to build: that rule keeps unreviewed
# configuration out of the database, and this row changes only through a CLI that leaves an audit event.
coach_control = Table(
    "coach_control",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=False),
    Column("mode", Unicode(16), nullable=False),
    Column("updated_at", UtcDateTime, nullable=False),
    CheckConstraint("id = 1", name="ck_coach_control_single_row"),
    CheckConstraint("mode IN ('live', 'scripted', 'coach_off', 'off')", name="ck_coach_control_mode"),
)

# Per-user rate limits shared by every replica (app/ratelimit.py): one row per request counted, by bucket
# ("<action>:<person>") and time (epoch seconds), pruned as new ones arrive. A person's id appears here but
# only for the length of the window, and never reaches a log, a span or the audit log.
rate_hit = Table(
    "rate_hit",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("bucket", Unicode(160), nullable=False),
    Column("at", Float, nullable=False),
    Index("ix_rate_hit_bucket_at", "bucket", "at"),
)
