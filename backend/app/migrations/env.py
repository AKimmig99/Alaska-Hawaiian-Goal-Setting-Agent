"""Alembic's environment. Migrations run on a connection handed in by app/migrate.py (never from alembic.ini)."""

from __future__ import annotations

from alembic import context

from app.db import metadata

config = context.config
connection = config.attributes["connection"]

context.configure(
    connection=connection,
    target_metadata=metadata,
    render_as_batch=connection.dialect.name == "sqlite",
    compare_type=True,
)
with context.begin_transaction():
    context.run_migrations()
