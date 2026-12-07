"""The kill switch row and the shared per-user rate-limit counters.

Revision ID: 0003
Revises: 0002
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mssql

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

UtcDateTime = sa.DateTime(timezone=True).with_variant(mssql.DATETIME2(), "mssql")


def upgrade() -> None:
    op.create_table(
        "coach_control",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=False),
        sa.Column("mode", sa.Unicode(16), nullable=False),
        sa.Column("updated_at", UtcDateTime, nullable=False),
        sa.CheckConstraint("id = 1", name="ck_coach_control_single_row"),
        sa.CheckConstraint("mode IN ('live', 'scripted', 'off')", name="ck_coach_control_mode"),
    )
    op.create_table(
        "rate_hit",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("bucket", sa.Unicode(160), nullable=False),
        sa.Column("at", sa.Float, nullable=False),
    )
    op.create_index("ix_rate_hit_bucket_at", "rate_hit", ["bucket", "at"])
