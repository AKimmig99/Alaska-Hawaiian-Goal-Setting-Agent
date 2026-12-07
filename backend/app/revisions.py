"""The person's revisions of goals already submitted in Career Runway.

A revision is stored here only, as a draft linked to the filed goal's opaque ref. It never
changes the filed goal and never reaches Career Runway: the person updates it there (R53).
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import delete, insert, select, update
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError

from .careerrunway import FiledGoal
from .db import draft_initiative, draft_revision, goal_draft, write_txn
from .drafts import SAVE_OUTCOME, DraftError, GoalIn, _to_date, audit_outcome, initiatives_of, to_api, validate

UNCHANGED = "This revision matches what's in Career Runway. Change something before saving."


def same_as_filed(goal: GoalIn, filed: FiledGoal) -> bool:
    return (
        goal.description == filed.description
        and goal.category == filed.category
        and goal.measure == filed.measure
        and goal.start_date == filed.start_date
        and goal.due_date == filed.due_date
        and goal.status == filed.status
        # A multiselect: order means nothing, so compare as a set.
        and set(goal.initiatives) == set(filed.initiatives)
    )


class RevisionRepo:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    def by_ref(self, person_ref: str) -> dict[str, dict]:
        """The person's saved revisions, keyed by the filed goal's ref."""
        with self.engine.connect() as conn:
            rows = conn.execute(
                select(goal_draft, draft_revision.c.revises_goal_ref)
                .join(draft_revision, draft_revision.c.draft_id == goal_draft.c.id)
                .where(draft_revision.c.person_ref == person_ref)
            ).mappings().all()
            return {
                r["revises_goal_ref"]: {**to_api(r, initiatives_of(conn, r["id"])), "revisesRef": r["revises_goal_ref"]}
                for r in rows
            }

    def save(self, person_ref: str, filed: FiledGoal, goal: GoalIn) -> dict:
        validate(goal)
        if same_as_filed(goal, filed):
            raise DraftError(422, UNCHANGED)
        now = datetime.now(timezone.utc)
        values = {
            "goal_description": goal.description,
            "measure_of_success": goal.measure,
            "category": goal.category,
            "cr_status": goal.status,
            "start_date": _to_date(goal.start_date),
            "due_date": _to_date(goal.due_date),
            "source": goal.source,
            "updated_at": now,
        }
        try:
            with write_txn(self.engine) as conn:
                did = conn.execute(
                    select(draft_revision.c.draft_id).where(
                        draft_revision.c.person_ref == person_ref, draft_revision.c.revises_goal_ref == filed.ref
                    )
                ).scalar_one_or_none()
                if did is None:
                    did = uuid.uuid4()
                    conn.execute(
                        insert(goal_draft).values(
                            id=did,
                            person_ref=person_ref,
                            plan_year=filed.plan_year,
                            plan_name=filed.plan_name,
                            state="draft",
                            position=0,
                            created_at=now,
                            **values,
                        )
                    )
                    conn.execute(
                        insert(draft_revision).values(
                            draft_id=did, person_ref=person_ref, revises_goal_ref=filed.ref, created_at=now
                        )
                    )
                else:
                    conn.execute(update(goal_draft).where(goal_draft.c.id == did).values(**values))
                conn.execute(delete(draft_initiative).where(draft_initiative.c.draft_id == did))
                for n, label in enumerate(goal.initiatives):
                    conn.execute(insert(draft_initiative).values(draft_id=did, initiative_label=label, position=n))
                audit_outcome(conn, did, SAVE_OUTCOME[goal.source], goal.source, goal.link)
        except IntegrityError as e:
            raise DraftError(409, "This revision was just saved somewhere else. Reload to see the latest.") from e
        return self.by_ref(person_ref)[filed.ref]

    def discard(self, person_ref: str, ref: str) -> None:
        with write_txn(self.engine) as conn:
            did = conn.execute(
                select(draft_revision.c.draft_id).where(
                    draft_revision.c.person_ref == person_ref, draft_revision.c.revises_goal_ref == ref
                )
            ).scalar_one_or_none()
            if did is None:
                return
            source = conn.execute(select(goal_draft.c.source).where(goal_draft.c.id == did)).scalar_one()
            conn.execute(delete(draft_revision).where(draft_revision.c.draft_id == did))
            conn.execute(delete(draft_initiative).where(draft_initiative.c.draft_id == did))
            conn.execute(delete(goal_draft).where(goal_draft.c.id == did))
            audit_outcome(conn, did, "discarded", source)
