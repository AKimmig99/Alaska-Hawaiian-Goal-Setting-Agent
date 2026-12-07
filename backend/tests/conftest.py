from __future__ import annotations

import os
import socket

import httpx
import httpx2
import pytest
from fastapi.testclient import TestClient

from app import telemetry
from app.coach.goal_drafts import CoachAnswers
from app.coach.personas import Persona, get_persona
from app.coach.role_profiles import FOCUS_AREAS, WORK_TYPES, role_profile
from app.coach.state_machine import CoachEvent, CoachSession, coach_step, create_session
from app.settings import Settings
from app.web import create_app

HR_PATH = [  # Imani, HR business partner (illustrative family people-hr)
    CoachEvent("start"),
    CoachEvent("choose", option_id="run"),
    CoachEvent("chooseMany", option_ids=("er-process", "coaching", "analytics")),
    CoachEvent("choose", option_id="interpersonal"),
    CoachEvent("choose", option_id="hard-conversations"),
    CoachEvent("choose", option_id="survey-pulse"),
]

SALES_PATH = [  # Tamsin, cargo account manager (illustrative family commercial-sales)
    CoachEvent("start"),
    CoachEvent("choose", option_id="run"),
    CoachEvent("chooseMany", option_ids=("renewals", "proposals", "crm")),
    CoachEvent("choose", option_id="operational"),
    CoachEvent("choose", option_id="proposal-speed"),
    CoachEvent("choose", option_id="proposal-turnaround"),
]

DE_PATH = [
    CoachEvent("start"),
    CoachEvent("choose", option_id="project"),
    CoachEvent("choose", option_id="streaming"),
    CoachEvent("choose", option_id="technical"),
    CoachEvent("choose", option_id="dq"),
    CoachEvent("choose", option_id="incident-reports"),
]


def ids():
    n = 0

    def make() -> str:
        nonlocal n
        n += 1
        return f"id{n}"

    return make


def persona(pid: str) -> Persona:
    p = get_persona(pid)
    assert p is not None
    return p


def run(events: list[CoachEvent], persona_id: str = "noor") -> list[CoachSession]:
    make = ids()
    s = create_session(persona(persona_id))
    out = [s]
    for e in events:
        s = coach_step(s, e, make)
        out.append(s)
    return out


def all_answer_paths(p: Persona) -> list[CoachAnswers]:
    """Every scripted path through the coach for a persona, as complete answers."""
    profile = role_profile(p.role_family)
    works: list[tuple[str, tuple[str, ...]]] = []
    for t in WORK_TYPES:
        opts = profile.work_types[t].options
        works += [(t, (o.id,)) for o in opts]
        if profile.work_types[t].kind == "multi":
            works.append((t, tuple(o.id for o in opts[:2])))
            works.append((t, tuple(o.id for o in opts[:3])))
    out = []
    for wt, wids in works:
        for focus in FOCUS_AREAS:
            for f in profile.focus[focus].options:
                for m in profile.measures:
                    out.append(CoachAnswers(work_type=wt, work_ids=wids, focus=focus, focus_id=f.id, measure_id=m.id))
    return out


def migrated_engine(url: str):
    """An engine on `url` with the schema brought up by the migrations (the app itself creates no schema)."""
    from app.db import open_engine

    return open_engine(url, auto_migrate=True)


def H(pid: str) -> dict[str, str]:
    return {"X-Demo-Persona": pid}


@pytest.fixture
def client(tmp_path):
    app = create_app(Settings(db_url=f"sqlite:///{tmp_path}/t.db", dist_dir=None, scripted_delay=False))
    with TestClient(app) as c:
        yield c


CONNECTOR_ENV_PREFIXES = ("SF_", "SMARTSHEET_", "GRAPH_", "CONNECTORS_")


# Loopback ports a test has opened itself (a fake OTLP endpoint): the only connections allowed.
LOOPBACK_PORTS: set[int] = set()


class NetworkBlocked(RuntimeError):
    """Raised when a test tries to reach the network. Tests never do; connectors use their fakes."""


@pytest.fixture(autouse=True)
def no_network(monkeypatch, tmp_path, request):
    """Every test runs offline and in mock mode, whatever the developer's shell has set.

    Any IPv4/IPv6 socket connect, and any use of httpx's real transport, raises. Connector
    variables are cleared so nothing can resolve to live, and snapshots go to a temp folder.
    """
    for name in list(os.environ):
        if name.startswith(CONNECTOR_ENV_PREFIXES):
            monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GOAL_COACH_AUTO_MIGRATE", "1")  # the explicit test path: the schema comes from the migrations at startup

    real_connect = socket.socket.connect
    real_connect_ex = socket.socket.connect_ex

    def guarded(real):
        def connect(self, address):
            if self.family in (socket.AF_INET, socket.AF_INET6):
                if address[0] in ("127.0.0.1", "::1") and address[1] in LOOPBACK_PORTS:
                    return real(self, address)
                raise NetworkBlocked(f"network access attempted in a test: {self.family.name}")
            return real(self, address)

        return connect

    monkeypatch.setattr(socket.socket, "connect", guarded(real_connect))
    monkeypatch.setattr(socket.socket, "connect_ex", guarded(real_connect_ex))

    def refuse(self, request):
        raise NetworkBlocked("httpx's real transport was used in a test")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", refuse)
    monkeypatch.setenv("DEMO_RESET_ENABLED", "1")  # the demo reset is off unless asked for; tests that check "off" unset it
    request.addfinalizer(LOOPBACK_PORTS.clear)
    request.addfinalizer(telemetry.shutdown)  # a test that turned telemetry on never leaves it on
    # The Anthropic SDK (app/llm.py) runs on httpx2: its real transport is refused too.
    monkeypatch.setattr(httpx2.HTTPTransport, "handle_request", refuse)
    for name in list(os.environ):
        if name.startswith(("ANTHROPIC_", "GOAL_COACH_LLM_", "GOAL_COACH_MODE", "TELEMETRY_", "LANGFUSE_", "OTEL_", "AZURE_TRACING_")):
            monkeypatch.delenv(name, raising=False)
    yield


# -- the database engines the shared-state tests run on ----------------------------------------------
# sqlite always; mssql (Azure SQL Edge in a container, `npm run test:api:mssql`) when GOAL_COACH_TEST_MSSQL_URL
# names a server (a URL on its `master` database). Each mssql test gets its own freshly created database.

MSSQL_URL = os.environ.get("GOAL_COACH_TEST_MSSQL_URL", "")
ENGINES = ["sqlite", pytest.param("mssql", marks=pytest.mark.mssql)]


class Db:
    """One empty database for one test, on either engine. `url` is what the app is configured with."""

    def __init__(self, kind: str, url: str, folder) -> None:
        self.kind, self.url, self.folder = kind, url, folder
        self._engines: list = []

    def __truediv__(self, name):  # `db / "x.log"`: a file next to the test's database
        return self.folder / name

    def engine(self):
        """A plain engine on the database (the app's own, with the dialect hooks, creating nothing)."""
        from app.db import make_engine

        e = make_engine(self.url)
        self._engines.append(e)
        return e

    def audit_rows(self) -> list[dict]:
        from sqlalchemy import select

        from app.db import audit_events

        with self.engine().connect() as conn:
            return [dict(r) for r in conn.execute(select(audit_events).order_by(audit_events.c.id)).mappings()]

    def tamper(self, statements, restore_triggers: bool = True) -> None:
        """What someone with database access does: drop the append-only triggers, change rows, put the triggers back."""
        from sqlalchemy import text

        from app.dialects import AUDIT_TRIGGERS, dialect_for

        engine = self.engine()
        with engine.begin() as conn:
            for name in AUDIT_TRIGGERS:
                conn.execute(text(f"DROP TRIGGER {name}"))
            for statement in statements:
                conn.execute(text(statement))
            if restore_triggers:
                for statement in dialect_for(engine).audit_protection_ddl():
                    conn.execute(text(statement))

    def query_plan(self, query) -> str:
        """The execution plan of a SQLAlchemy query, as text, on this engine."""
        engine = self.engine()
        sql = str(query.compile(engine, compile_kwargs={"literal_binds": True}))
        if self.kind == "sqlite":
            with engine.connect() as conn:
                return " ".join(str(r[3]) for r in conn.exec_driver_sql("EXPLAIN QUERY PLAN " + sql))
        raw = engine.raw_connection()
        try:
            cur = raw.cursor()
            cur.execute("SET SHOWPLAN_XML ON")
            cur.execute(sql)
            plan = " ".join(str(r[0]) for r in cur.fetchall())
            cur.execute("SET SHOWPLAN_XML OFF")
            return plan
        finally:
            raw.close()

    def close(self) -> None:
        for e in self._engines:
            e.dispose()


@pytest.fixture(params=ENGINES)
def db(request, tmp_path):
    """An empty database on each engine. The schema is the app's job: it comes from the migrations at startup."""
    if request.param == "sqlite":
        target = Db("sqlite", f"sqlite:///{tmp_path}/t.db", tmp_path)
        yield target
        target.close()
        return
    if not MSSQL_URL:
        pytest.skip("mssql: set GOAL_COACH_TEST_MSSQL_URL (or run `npm run test:api:mssql`)")
    import uuid as _uuid

    from sqlalchemy import create_engine, text
    from sqlalchemy.engine import make_url

    name = f"t_{_uuid.uuid4().hex[:16]}"
    server = create_engine(MSSQL_URL, isolation_level="AUTOCOMMIT")
    with server.connect() as conn:
        conn.execute(text(f"CREATE DATABASE {name}"))
    target = Db("mssql", make_url(MSSQL_URL).set(database=name).render_as_string(hide_password=False), tmp_path)
    LOOPBACK_PORTS.add(make_url(MSSQL_URL).port or 1433)
    yield target
    target.close()
    with server.connect() as conn:
        conn.execute(text(f"ALTER DATABASE {name} SET SINGLE_USER WITH ROLLBACK IMMEDIATE"))
        conn.execute(text(f"DROP DATABASE {name}"))
    server.dispose()
