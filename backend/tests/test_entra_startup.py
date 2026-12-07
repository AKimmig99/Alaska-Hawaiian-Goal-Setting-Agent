"""Startup behaviour the Entra work adds: /healthz never touches the database, and the app checks it is DENIED UPDATE and DELETE on the audit table
(Azure SQL) before serving. Runs on SQLite and (npm run test:api:mssql) Azure SQL Edge, where a low-privilege login with the DENY gives the 0 case
and `sa` gives the 1 case."""

from __future__ import annotations

import logging
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from app.settings import Settings
from app.web import create_app


def app_in(db, env: str, url: str | None = None):
    return create_app(Settings(db_url=url or db.url, dist_dir=None, scripted_delay=False, app_env=env))


# -- /healthz is not the database --------------------------------------------------------------------------------------------------


def test_healthz_stays_200_when_the_database_is_unreachable_and_readyz_says_so(db):
    """A database or Entra outage must make pods not-ready (readyz), never restart them (healthz): liveness has no I/O."""
    with TestClient(app_in(db, "local")) as c:
        assert c.get("/healthz").status_code == 200 and c.get("/readyz").status_code == 200
        broken = create_engine("sqlite:////nonexistent-dir/goal-coach.db")  # every connection fails
        c.app.state.engine = broken
        c.app.state.mode_store.engine = broken
        c.app.state.sessions.engine = broken
        assert c.get("/healthz").status_code == 200 and c.get("/healthz").json() == {"status": "ok"}
        r = c.get("/readyz")
        assert r.status_code == 503 and r.json() == {"status": "unavailable"}  # a bare 503: no exception text, host or URL


# -- the audit DENY self-check -------------------------------------------------------------------------------------------------------


def low_privilege_login(db):
    """A login that reads and writes but is DENIED UPDATE and DELETE on audit_events: the app identity of scratch. Returns (url, cleanup)."""
    name, password = f"app_{uuid.uuid4().hex[:10]}", f"Pw!{uuid.uuid4().hex}Aa1"
    engine = create_engine(db.url, isolation_level="AUTOCOMMIT")
    with engine.connect() as c:
        for stmt in (
            f"CREATE LOGIN [{name}] WITH PASSWORD = '{password}', CHECK_POLICY = OFF",
            f"CREATE USER [{name}] FOR LOGIN [{name}]",
            f"ALTER ROLE db_datareader ADD MEMBER [{name}]",
            f"ALTER ROLE db_datawriter ADD MEMBER [{name}]",
            f"DENY UPDATE, DELETE ON OBJECT::dbo.audit_events TO [{name}]",
        ):
            c.execute(text(stmt))

    def cleanup():
        with engine.connect() as c:
            for (sid,) in c.execute(text("SELECT session_id FROM sys.dm_exec_sessions WHERE login_name = :n"), {"n": name}).all():
                c.execute(text(f"KILL {int(sid)}"))  # a pooled connection can outlive the test; a login in use can't be dropped
            c.execute(text(f"DROP LOGIN [{name}]"))
        engine.dispose()

    return make_url(db.url).set(username=name, password=password).render_as_string(hide_password=False), cleanup


def test_sqlite_has_nothing_to_check_so_production_starts(db):
    if db.kind != "sqlite":
        pytest.skip("the SQLite case")
    with TestClient(app_in(db, "production")) as c:
        assert c.get("/readyz").status_code == 200


def test_a_login_that_can_update_or_delete_audit_rows_is_refused_in_production_logged_in_nonprod_and_skipped_locally(db, caplog):
    if db.kind != "mssql":
        pytest.skip("Azure SQL only: SQLite has no permissions to check")
    with TestClient(app_in(db, "local")):  # sa creates the schema (local skips the check, even though sa may UPDATE)
        pass
    assert "may UPDATE and DELETE" not in caplog.text
    # `sa` is db_owner: HAS_PERMS_BY_NAME says 1 for both
    with pytest.raises(RuntimeError, match=r"Refusing to start: this database login may UPDATE and DELETE rows in audit_events"):
        with TestClient(app_in(db, "production")):
            pass
    with caplog.at_level(logging.ERROR, logger="goal_coach.audit"):
        with TestClient(app_in(db, "nonprod")) as c:  # nonprod starts, loudly
            assert c.get("/readyz").status_code == 200
    assert "audit_events permission check failed" in caplog.text and "may UPDATE and DELETE" in caplog.text


def test_a_login_denied_update_and_delete_starts_in_production(db, caplog):
    if db.kind != "mssql":
        pytest.skip("Azure SQL only")
    with TestClient(app_in(db, "local")):
        pass
    url, cleanup = low_privilege_login(db)
    try:
        with caplog.at_level(logging.ERROR, logger="goal_coach.audit"):
            with TestClient(app_in(db, "production", url)) as c:
                assert c.get("/readyz").status_code == 200
        assert "permission check failed" not in caplog.text
        # and the permission really is absent: the database refuses it (the triggers would refuse it as well)
        low = create_engine(url)
        with low.connect() as conn:
            assert conn.execute(text("SELECT HAS_PERMS_BY_NAME('dbo.audit_events', 'OBJECT', 'DELETE')")).scalar() == 0
            assert conn.execute(text("SELECT HAS_PERMS_BY_NAME('dbo.audit_events', 'OBJECT', 'UPDATE')")).scalar() == 0
        with pytest.raises(Exception, match="(?i)permission"):
            with low.begin() as conn:
                conn.execute(text("DELETE FROM dbo.audit_events WHERE 1 = 0"))
        low.dispose()
    finally:
        cleanup()
