"""Shared state: coach sessions, connector snapshots and generic server-side sessions, so any replica can serve any request.

Revision ID: 0002
Revises: 0001
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mssql

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

UtcDateTime = sa.DateTime(timezone=True).with_variant(mssql.DATETIME2(), "mssql")


def upgrade() -> None:
    op.create_table(
        "coach_session",
        sa.Column("id", sa.Unicode(32), primary_key=True),
        sa.Column("persona_ref", sa.Unicode(128), nullable=False),
        sa.Column("telemetry_id", sa.Unicode(32), nullable=False),
        sa.Column("state", sa.UnicodeText, nullable=False),
        sa.Column("next_msg", sa.Integer, nullable=False),
        sa.Column("turns", sa.Integer, nullable=False),
        sa.Column("version", sa.Integer, nullable=False),
        sa.Column("created_at", UtcDateTime, nullable=False),
        sa.Column("updated_at", UtcDateTime, nullable=False),
    )
    op.create_index("ix_coach_session_telemetry", "coach_session", ["telemetry_id"])
    op.create_index("ix_coach_session_updated", "coach_session", ["updated_at"])
    op.create_table(
        "connector_snapshot",
        sa.Column("name", sa.Unicode(32), primary_key=True),
        sa.Column("payload", sa.UnicodeText, nullable=False),
        sa.Column("updated_at", UtcDateTime, nullable=False),
    )
    op.create_table(
        "server_session",
        sa.Column("id", sa.Unicode(64), primary_key=True),
        sa.Column("kind", sa.Unicode(16), nullable=False),
        sa.Column("subject", sa.Unicode(128), nullable=True),
        sa.Column("data", sa.UnicodeText, nullable=False),
        sa.Column("created_at", UtcDateTime, nullable=False),
        sa.Column("last_seen_at", UtcDateTime, nullable=False),
    )
    op.create_index("ix_server_session_last_seen", "server_session", ["last_seen_at"])
    op.create_index("ix_server_session_subject", "server_session", ["subject"])
