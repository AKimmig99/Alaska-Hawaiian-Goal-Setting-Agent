"""Scheduled jobs (LLD-04: the CronJobs). The Graph credential lives here and nowhere in the web process.

Nothing under `app.jobs` may be imported by `app.web` or anything it imports, and nothing here may import
`app.connectors.successfactors` (CON18). `tests/test_role_context_credentials.py` checks both.
"""

from __future__ import annotations

from pathlib import Path

from sqlalchemy import inspect
from sqlalchemy.engine import Engine, make_url

from ..db import make_engine


def read_engine(url: str) -> Engine | None:
    """An engine for reading `role_contexts` that creates nothing: no file, no schema. None when the
    database or the table does not exist yet (callers treat that as an empty table)."""
    parsed = make_url(url)
    if parsed.get_backend_name() == "sqlite" and parsed.database not in (None, "", ":memory:") and not Path(parsed.database).exists():
        return None
    engine = make_engine(url)
    if not inspect(engine).has_table("role_contexts"):
        engine.dispose()
        return None
    return engine
