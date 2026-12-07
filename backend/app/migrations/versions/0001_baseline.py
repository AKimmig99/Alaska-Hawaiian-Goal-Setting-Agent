"""Baseline: the whole schema as it stood on main (drafts, revisions, the Goal_ budget, the audit log, role contexts).

The audit log's append-only protection and its draft-link index are engine-specific and come from the
dialect hook (app/dialects.py): triggers on SQLite, INSTEAD OF triggers and a JSON_VALUE filtered index on
Azure SQL. Tables are written out by hand, not read from app.db, so this revision never changes under you.

Revision ID: 0001
Revises:
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mssql

from app.dialects import dialect_for

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

UtcDateTime = sa.DateTime(timezone=True).with_variant(mssql.DATETIME2(), "mssql")


def upgrade() -> None:
    op.create_table(
        "goal_draft",
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column("person_ref", sa.Unicode(128), nullable=False),
        sa.Column("plan_year", sa.Integer, nullable=False),
        sa.Column("plan_name", sa.Unicode(128), nullable=False),
        sa.Column("state", sa.Unicode(16), nullable=False),
        sa.Column("position", sa.Integer, nullable=False),
        sa.Column("goal_description", sa.Unicode(500), nullable=False),
        sa.Column("measure_of_success", sa.Unicode(1000), nullable=False),
        sa.Column("category", sa.Unicode(64), nullable=True),
        sa.Column("cr_status", sa.Unicode(32), nullable=False),
        sa.Column("start_date", sa.Date, nullable=True),
        sa.Column("due_date", sa.Date, nullable=True),
        sa.Column("source", sa.Unicode(16), nullable=False),
        sa.Column("created_at", UtcDateTime, nullable=False),
        sa.Column("updated_at", UtcDateTime, nullable=False),
    )
    op.create_index("ix_goal_draft_person_year", "goal_draft", ["person_ref", "plan_year"])
    op.create_table(
        "draft_initiative",
        sa.Column("draft_id", sa.Uuid, sa.ForeignKey("goal_draft.id"), primary_key=True),
        sa.Column("initiative_label", sa.Unicode(128), primary_key=True),
        sa.Column("position", sa.Integer, nullable=False),
    )
    op.create_table(
        "draft_revision",
        sa.Column("draft_id", sa.Uuid, sa.ForeignKey("goal_draft.id"), primary_key=True),
        sa.Column("person_ref", sa.Unicode(128), nullable=False),
        sa.Column("revises_goal_ref", sa.Unicode(128), nullable=False),
        sa.Column("created_at", UtcDateTime, nullable=False),
        sa.UniqueConstraint("person_ref", "revises_goal_ref", name="uq_draft_revision_person_goal"),
    )
    op.create_table(
        "sf_goal_call",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("at", sa.Float, nullable=False),
    )
    op.create_index("ix_sf_goal_call_at", "sf_goal_call", ["at"])
    op.create_table(
        "audit_events",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=False),
        sa.Column("ts", sa.Unicode(32), nullable=False),
        sa.Column("event_type", sa.Unicode(32), nullable=False),
        sa.Column("session_id", sa.Unicode(32), nullable=True),
        sa.Column("attrs", sa.UnicodeText, nullable=False),
        sa.Column("prompt_version", sa.Unicode(64), nullable=False),
        sa.Column("app_version", sa.Unicode(16), nullable=False),
        sa.Column("prev_hash", sa.Unicode(64), nullable=False, unique=True),
        sa.Column("hash", sa.Unicode(64), nullable=False, unique=True),
    )
    hook = dialect_for(op.get_bind())
    for statement in (*hook.proposal_index_ddl(), *hook.audit_protection_ddl()):
        op.execute(statement)
    op.create_table(
        "role_contexts",
        sa.Column("normalised_title", sa.Unicode(256), primary_key=True),
        sa.Column("display_title", sa.Unicode(256), nullable=False),
        sa.Column("source_item_id", sa.Unicode(256), nullable=False),
        sa.Column("source_etag", sa.Unicode(256), nullable=False),
        sa.Column("source_modified", sa.Unicode(40), nullable=True),
        sa.Column("status", sa.Unicode(16), nullable=False),
        sa.Column("reason", sa.Unicode(32), nullable=True),
        sa.Column("section_summary", sa.UnicodeText, nullable=True),
        sa.Column("section_responsibilities", sa.UnicodeText, nullable=True),
        sa.Column("section_skills", sa.UnicodeText, nullable=True),
        sa.Column("fetched_at", sa.Unicode(40), nullable=False),
    )
