"""The kill switch gains `coach_off`: the admin turns the coach (and every model call) off while the rest of the app keeps
working. `off` stays the operator's whole-app maintenance mode.

Only the CHECK constraint changes. SQLite can't alter a constraint, so the table is rebuilt from an explicit definition
(batch mode, rows copied); Azure SQL drops and recreates the constraint in place.

Rolling the app back past this revision while the row says `coach_off`: the old code reads an unknown value and serves
`scripted` (its fail-safe), so set the switch to `scripted` or `off` before a rollback (README, "Kill switch").

Revision ID: 0004
Revises: 0003
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mssql

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

UtcDateTime = sa.DateTime(timezone=True).with_variant(mssql.DATETIME2(), "mssql")
NAME = "ck_coach_control_mode"
NEW = "mode IN ('live', 'scripted', 'coach_off', 'off')"
OLD = "mode IN ('live', 'scripted', 'off')"


def _table(check: str) -> sa.Table:
    return sa.Table(
        "coach_control",
        sa.MetaData(),
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=False),
        sa.Column("mode", sa.Unicode(16), nullable=False),
        sa.Column("updated_at", UtcDateTime, nullable=False),
        sa.CheckConstraint("id = 1", name="ck_coach_control_single_row"),
        sa.CheckConstraint(check, name=NAME),
    )


def _swap(check: str) -> None:
    if op.get_context().dialect.name == "sqlite":
        with op.batch_alter_table("coach_control", recreate="always", copy_from=_table(check)):
            pass
    else:
        op.drop_constraint(NAME, "coach_control", type_="check")
        op.create_check_constraint(NAME, "coach_control", check)


def upgrade() -> None:
    _swap(NEW)


def downgrade() -> None:
    op.execute("UPDATE coach_control SET mode = 'off' WHERE mode = 'coach_off'")  # the safe side of the old constraint
    _swap(OLD)
