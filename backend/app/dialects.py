"""The one place that knows which database engine is underneath.

SQLite is the local and test engine. Azure SQL (SQL Server, T-SQL) is the server engine, provisional until
Alaska's DBA team settles D37. Everything the rest of the app does is SQLAlchemy Core and engine-neutral
except the four things below, which sit behind this hook so that swapping the engine touches this file
and nothing else:

- the append-only protection on audit_events (triggers that reject UPDATE and DELETE),
- the lock that serialises audit appends (the head row is read, then head + 1 written),
- the draft-link lookup: which audit row proposed a draft id (an index over a JSON attribute),
- idempotent upserts (insert, or replace the row with the same key).

`dialect_for(engine)` picks the implementation from the engine's dialect name. Unknown engines raise at
first use, rather than quietly running without append-only protection.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from typing import Any

from sqlalchemy import Select, Table, event, literal_column, select, text
from sqlalchemy.dialects import sqlite as sqlite_dialect
from sqlalchemy.engine import Connection, Engine

AUDIT_TRIGGERS = ("audit_events_no_update", "audit_events_no_delete")
APPEND_ONLY_MESSAGE = "audit_events is append-only"
AUDIT_LOCK = "goal_coach_audit_append"
MIGRATE_LOCK = "goal_coach_migrate"
PROPOSAL_INDEX = "ix_audit_events_proposal"


class UnsupportedEngine(RuntimeError):
    pass


class Dialect:
    """What an engine must provide. See the module docstring."""

    name = ""

    def configure_engine(self, engine: Engine) -> None:
        """Per-connection setup (pragmas, how transactions begin)."""

    def begin_write(self, engine: Engine):
        """`engine.begin()` for a transaction that may append to the audit log: the append lock is held
        from its first statement to its commit."""
        raise NotImplementedError

    def audit_protection_ddl(self) -> list[str]:
        """Statements that make audit_events append-only (run once, by the baseline migration)."""
        raise NotImplementedError

    def audit_protection_missing(self, conn: Connection) -> list[str]:
        """The names of the audit_events protections that are not in place (verify reports them)."""
        raise NotImplementedError

    def audit_rewrite_permissions(self, conn: Connection) -> list[str]:
        """The audit-table rewrites ("UPDATE", "DELETE") this connection's own login is still PERMITTED to run. The append-only triggers
        refuse them anyway; where the database also has permissions (Azure SQL), the app identity is DENIED them, and this is how
        the app checks at startup that the DENY is really in place. SQLite has no permissions to check: nothing to report."""
        return []

    def proposal_index_ddl(self) -> list[str]:
        """Statements that create the draft-link index (run once, by the baseline migration)."""
        raise NotImplementedError

    def proposal_query(self, table: Table, draft_id: str) -> Select:
        """The session of the draft_proposed row carrying `draft_id`."""
        raise NotImplementedError

    def upsert(self, conn: Connection, table: Table, keys: Sequence[str], values: Mapping[str, Any]) -> None:
        """Insert `values`, or update the row with the same `keys` columns. One statement, safe to retry
        and to race: two writers of the same key leave one row."""
        raise NotImplementedError

    def migration_engine(self, engine: Engine) -> Engine:
        """The engine a migration run uses (SQLite takes its write lock at BEGIN, so two runs queue)."""
        return engine

    @contextmanager
    def migration_lock(self, conn: Connection) -> Iterator[None]:
        """Serialise two migration runs against one database (a Job and an initContainer, say)."""
        yield


class SqliteDialect(Dialect):
    name = "sqlite"

    def configure_engine(self, engine: Engine) -> None:
        @event.listens_for(engine, "connect")
        def _pragmas(conn, _record):  # pragma: no cover - trivial
            conn.execute("PRAGMA foreign_keys=ON")
            conn.isolation_level = None  # pysqlite stops guessing: the begin hook below starts every transaction

        @event.listens_for(engine, "begin")
        def _begin(conn):
            # A write transaction takes SQLite's write lock at BEGIN, so the audit chain's head is read under
            # it: concurrent appends queue (the busy timeout) instead of racing for id = head + 1.
            conn.exec_driver_sql("BEGIN IMMEDIATE" if conn.get_execution_options().get("write_lock") else "BEGIN")

    def begin_write(self, engine: Engine):
        return engine.execution_options(write_lock=True).begin()

    def migration_engine(self, engine: Engine) -> Engine:
        return engine.execution_options(write_lock=True)  # BEGIN IMMEDIATE: a second run waits for the first to commit

    def audit_protection_ddl(self) -> list[str]:
        return [
            f"CREATE TRIGGER {name} BEFORE {op} ON audit_events BEGIN SELECT RAISE(ABORT, '{APPEND_ONLY_MESSAGE}'); END"
            for name, op in zip(AUDIT_TRIGGERS, ("UPDATE", "DELETE"))
        ]

    def audit_protection_missing(self, conn: Connection) -> list[str]:
        have = set(conn.execute(text("SELECT name FROM sqlite_master WHERE type='trigger' AND tbl_name='audit_events'")).scalars())
        return [name for name in AUDIT_TRIGGERS if name not in have]

    def proposal_index_ddl(self) -> list[str]:
        # Partial, so it holds only draft_proposed rows. The query names the event type as a literal to use it.
        return [f"CREATE INDEX {PROPOSAL_INDEX} ON audit_events (attrs) WHERE event_type = 'draft_proposed'"]

    def proposal_query(self, table: Table, draft_id: str) -> Select:
        from .telemetry.audit import canonical  # lazy: audit imports db. The row's attrs are exactly {"app.draft_id": id}

        return select(table.c.session_id).where(table.c.event_type == literal_column("'draft_proposed'"), table.c.attrs == canonical({"app.draft_id": draft_id}))

    def upsert(self, conn: Connection, table: Table, keys: Sequence[str], values: Mapping[str, Any]) -> None:
        stmt = sqlite_dialect.insert(table).values(**values)
        update = {k: v for k, v in values.items() if k not in keys}
        conn.execute(stmt.on_conflict_do_update(index_elements=list(keys), set_=update) if update else stmt.on_conflict_do_nothing(index_elements=list(keys)))


class MssqlDialect(Dialect):
    """Azure SQL / SQL Server. Provisional until D37."""

    name = "mssql"

    def begin_write(self, engine: Engine):
        @contextmanager
        def txn() -> Iterator[Connection]:
            with engine.begin() as conn:
                # sp_getapplock, owned by the transaction: released at commit or rollback, so a crashed
                # writer never leaves it held. Taken before any other statement, so a writer waits here
                # holding no row locks (no deadlock with a writer that is mid-transaction).
                status = conn.execute(
                    text("SET NOCOUNT ON; DECLARE @r int; EXEC @r = sp_getapplock @Resource = :res, @LockMode = 'Exclusive', @LockOwner = 'Transaction', @LockTimeout = 30000; SELECT @r"),
                    {"res": AUDIT_LOCK},
                ).scalar_one()
                if status < 0:
                    raise RuntimeError(f"could not take the audit append lock (sp_getapplock status {status})")
                yield conn

        return txn()

    def audit_protection_ddl(self) -> list[str]:
        return [
            f"CREATE TRIGGER {name} ON audit_events INSTEAD OF {op} AS BEGIN THROW 51000, '{APPEND_ONLY_MESSAGE}', 1; END"
            for name, op in zip(AUDIT_TRIGGERS, ("UPDATE", "DELETE"))
        ]

    def audit_protection_missing(self, conn: Connection) -> list[str]:
        have = set(conn.execute(text("SELECT name FROM sys.triggers WHERE parent_id = OBJECT_ID('audit_events') AND is_instead_of_trigger = 1 AND is_disabled = 0")).scalars())
        return [name for name in AUDIT_TRIGGERS if name not in have]

    def audit_rewrite_permissions(self, conn: Connection) -> list[str]:
        return [op for op in ("UPDATE", "DELETE") if conn.execute(text("SELECT HAS_PERMS_BY_NAME('dbo.audit_events', 'OBJECT', :op)"), {"op": op}).scalar() == 1]

    def proposal_index_ddl(self) -> list[str]:
        # JSON_VALUE is deterministic, so the extracted draft id can be a persisted computed column and be
        # indexed. The filtered index holds only draft_proposed rows.
        return [
            "ALTER TABLE audit_events ADD proposal_draft_id AS CAST(JSON_VALUE(attrs, '$.\"app.draft_id\"') AS VARCHAR(64)) PERSISTED",
            f"CREATE INDEX {PROPOSAL_INDEX} ON audit_events (proposal_draft_id) WHERE event_type = 'draft_proposed'",
        ]

    def proposal_query(self, table: Table, draft_id: str) -> Select:
        return select(table.c.session_id).where(table.c.event_type == literal_column("'draft_proposed'"), literal_column("proposal_draft_id") == draft_id)

    def upsert(self, conn: Connection, table: Table, keys: Sequence[str], values: Mapping[str, Any]) -> None:
        prep = conn.dialect.identifier_preparer
        cols = list(values)
        src = ", ".join(f":{c} AS {prep.quote(c)}" for c in cols)
        on = " AND ".join(f"t.{prep.quote(k)} = s.{prep.quote(k)}" for k in keys)
        sets = ", ".join(f"t.{prep.quote(c)} = s.{prep.quote(c)}" for c in cols if c not in keys)
        matched = f"WHEN MATCHED THEN UPDATE SET {sets} " if sets else ""
        insert_cols = ", ".join(prep.quote(c) for c in cols)
        insert_vals = ", ".join(f"s.{prep.quote(c)}" for c in cols)
        # HOLDLOCK: the MERGE takes a range lock, so two racing upserts of one key can't both insert.
        sql = f"MERGE {prep.format_table(table)} WITH (HOLDLOCK) AS t USING (SELECT {src}) AS s ON {on} {matched}WHEN NOT MATCHED THEN INSERT ({insert_cols}) VALUES ({insert_vals});"
        stmt = text(sql).bindparams(*(_typed(table, c, values[c]) for c in cols))
        conn.execute(stmt)

    @contextmanager
    def migration_lock(self, conn: Connection) -> Iterator[None]:
        status = conn.execute(
            text("SET NOCOUNT ON; DECLARE @r int; EXEC @r = sp_getapplock @Resource = :res, @LockMode = 'Exclusive', @LockOwner = 'Session', @LockTimeout = 600000; SELECT @r"),
            {"res": MIGRATE_LOCK},
        ).scalar_one()
        if status < 0:
            raise RuntimeError(f"could not take the migration lock (sp_getapplock status {status})")
        try:
            yield
        finally:
            conn.execute(text("EXEC sp_releaseapplock @Resource = :res, @LockOwner = 'Session'"), {"res": MIGRATE_LOCK})


def _typed(table: Table, column: str, value: Any):
    from sqlalchemy import bindparam

    return bindparam(column, value, type_=table.c[column].type)


_DIALECTS: dict[str, Dialect] = {"sqlite": SqliteDialect(), "mssql": MssqlDialect()}


def dialect_for(engine_or_conn: Engine | Connection) -> Dialect:
    name = engine_or_conn.dialect.name
    try:
        return _DIALECTS[name]
    except KeyError:
        raise UnsupportedEngine(f"database engine {name!r} is not supported (sqlite for local work, mssql for Azure SQL)") from None
