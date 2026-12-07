"""Saved goal drafts, per person. Saved here is NOT filed in Career Runway (R53)."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date, datetime, timezone

from sqlalchemy import delete, func, insert, select, update
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError

from .coach.goal_form import date_block_reason, save_block_reason
from .coach.reference import CATEGORY_VALUES, INITIATIVES, PLAN_YEAR, STATUSES, plan_name
from .db import blank_coach_session, draft_initiative, draft_revision, goal_draft, write_txn
from .telemetry import audit

MAX_GOALS = 5
SOURCES = ("self", "coach", "coach-edited")
# What saving a draft means for the audit log (human oversight, Art 14): a coach draft kept as it came,
# kept after the person changed it, or a draft the person wrote.
SAVE_OUTCOME = {"coach": "accepted", "coach-edited": "edited", "self": "saved"}


def audit_outcome(conn, draft_id: uuid.UUID, outcome: str, source: str, link: ProposalLink | None = None) -> None:
    """draft_outcome, written in the caller's transaction: ids and categories only, never the goal.

    A verified link puts the proposal's id on the row and the proposing session as its session_id, so the
    export joins proposal to outcome. With no link sent (a re-save after a reload, a discard), the earlier
    row's link is copied as it was, with no new lookup. An id that didn't verify is flagged, and the save
    went through."""
    attrs = {"app.saved_draft_id": draft_id.hex, "app.draft_outcome": outcome, "app.draft_source": source}
    session_id = None
    if link is None:
        prior = audit.prior_link(conn, draft_id.hex)
        link = ProposalLink(prior[2], prior[0], prior[1]) if prior else None
    if link is not None:
        attrs["app.link"] = link.status
        if link.status in ("linked", "proposed"):
            attrs["app.draft_id"], session_id = link.draft_id, link.session_id
    audit.emit("draft_outcome", attrs, conn=conn, session_id=session_id)
    if link is not None and link.status == "linked" and session_id is not None:
        blank_coach_session(conn, session_id)  # the conversation is over: its free text goes now, with the save or discard


class DraftError(Exception):
    def __init__(self, status: int, detail: str) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail


@dataclass(frozen=True)
class GoalIn:
    description: str
    category: str | None
    measure: str
    start_date: str
    due_date: str
    status: str
    initiatives: tuple[str, ...]
    source: str
    position: int
    # Every saved draft's id in screen order, so saved order always matches what the person sees.
    order: tuple[str, ...] = ()
    # The coach proposal this goal says it came from, as the route checked it (None: none was sent).
    link: "ProposalLink | None" = None


@dataclass(frozen=True)
class ProposalLink:
    """A save's claim to a coach proposal. `draft_id` and `session_id` are set only when it was verified."""

    status: str  # "linked" | "proposed" | "unverified"
    draft_id: str | None = None
    session_id: str | None = None


def _to_date(value: str) -> date | None:
    # Already checked by date_block_reason.
    return date.fromisoformat(value) if value else None


def _iso_utc(dt: datetime) -> str:
    # SQLite hands timezone-aware columns back naive; they were written as UTC.
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def validate(goal: GoalIn) -> None:
    reason = save_block_reason(goal.description, goal.measure) or date_block_reason(goal.start_date, goal.due_date)
    if reason:
        raise DraftError(422, reason)
    if goal.category is not None and goal.category not in CATEGORY_VALUES:
        raise DraftError(422, "Category must be one of Career Runway's options.")
    if goal.status not in STATUSES:
        raise DraftError(422, "Status must be one of Career Runway's options.")
    if any(i not in INITIATIVES for i in goal.initiatives) or len(set(goal.initiatives)) != len(goal.initiatives):
        raise DraftError(422, "Initiatives must be Career Runway's options, each at most once.")
    if goal.source not in SOURCES:
        raise DraftError(422, "Unknown draft source.")


def _not_revision():
    # Revisions live in goal_draft too, but they are never drafts: not listed, not counted.
    return goal_draft.c.id.not_in(select(draft_revision.c.draft_id))


def initiatives_of(conn, draft_id) -> list[str]:
    return list(
        conn.execute(
            select(draft_initiative.c.initiative_label)
            .where(draft_initiative.c.draft_id == draft_id)
            .order_by(draft_initiative.c.position)
        ).scalars()
    )


def to_api(r, initiatives: list[str]) -> dict:
    return {
        "id": str(r["id"]),
        "description": r["goal_description"],
        "category": r["category"],
        "measure": r["measure_of_success"],
        "startDate": r["start_date"].isoformat() if r["start_date"] else "",
        "dueDate": r["due_date"].isoformat() if r["due_date"] else "",
        "status": r["cr_status"],
        "initiatives": initiatives,
        "source": r["source"],
        "savedAt": _iso_utc(r["updated_at"]),
    }


class DraftRepo:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    def list_for(self, person_ref: str) -> list[dict]:
        with self.engine.connect() as conn:
            rows = conn.execute(
                select(goal_draft)
                .where(goal_draft.c.person_ref == person_ref, goal_draft.c.plan_year == PLAN_YEAR, _not_revision())
                .order_by(goal_draft.c.position, goal_draft.c.created_at)
            ).mappings().all()
            return [to_api(r, initiatives_of(conn, r["id"])) for r in rows]

    @staticmethod
    def _is_revision(conn, did) -> bool:
        return conn.execute(select(draft_revision.c.draft_id).where(draft_revision.c.draft_id == did)).first() is not None

    def upsert(self, person_ref: str, draft_id: str, goal: GoalIn) -> dict:
        try:
            did = uuid.UUID(draft_id)
        except ValueError as e:
            raise DraftError(422, "Draft id must be a UUID.") from e
        validate(goal)
        start, due = _to_date(goal.start_date), _to_date(goal.due_date)
        now = datetime.now(timezone.utc)
        values = {
            "position": goal.position,
            "goal_description": goal.description,
            "measure_of_success": goal.measure,
            "category": goal.category,
            "cr_status": goal.status,
            "start_date": start,
            "due_date": due,
            "source": goal.source,
            "updated_at": now,
        }
        cap = DraftError(409, f"You can have up to {MAX_GOALS} goals.")
        try:
            with write_txn(self.engine) as conn:
                owner = conn.execute(select(goal_draft.c.person_ref).where(goal_draft.c.id == did)).scalar_one_or_none()
                if (owner is not None and owner != person_ref) or self._is_revision(conn, did):
                    raise DraftError(404, "No such draft.")
                if owner is None:
                    if self._count(conn, person_ref) >= MAX_GOALS:
                        raise cap
                    conn.execute(
                        insert(goal_draft).values(
                            id=did, person_ref=person_ref, plan_year=PLAN_YEAR, plan_name=plan_name(), state="draft", created_at=now, **values
                        )
                    )
                    # Re-check inside the same transaction: two tabs inserting at once must not make six.
                    if self._count(conn, person_ref) > MAX_GOALS:
                        raise cap
                else:
                    conn.execute(update(goal_draft).where(goal_draft.c.id == did).values(**values))
                conn.execute(delete(draft_initiative).where(draft_initiative.c.draft_id == did))
                for n, label in enumerate(goal.initiatives):
                    conn.execute(insert(draft_initiative).values(draft_id=did, initiative_label=label, position=n))
                self._renumber(conn, person_ref, goal.order)
                audit_outcome(conn, did, SAVE_OUTCOME[goal.source], goal.source, goal.link)
        except IntegrityError as e:
            # The same new id saved twice at once (e.g. two tabs).
            raise DraftError(409, "This goal was just saved somewhere else. Reload to see the latest.") from e
        return next(d for d in self.list_for(person_ref) if d["id"] == str(did))

    @staticmethod
    def _count(conn, person_ref: str) -> int:
        return conn.execute(
            select(func.count())
            .select_from(goal_draft)
            .where(goal_draft.c.person_ref == person_ref, goal_draft.c.plan_year == PLAN_YEAR, _not_revision())
        ).scalar_one()

    @staticmethod
    def _renumber(conn, person_ref: str, order: tuple[str, ...]) -> None:
        for n, raw in enumerate(order):
            try:
                oid = uuid.UUID(raw)
            except ValueError:
                continue
            conn.execute(update(goal_draft).where(goal_draft.c.id == oid, goal_draft.c.person_ref == person_ref).values(position=n))

    def delete(self, person_ref: str, draft_id: str) -> None:
        try:
            did = uuid.UUID(draft_id)
        except ValueError:
            return
        with write_txn(self.engine) as conn:
            row = conn.execute(select(goal_draft.c.person_ref, goal_draft.c.source).where(goal_draft.c.id == did)).first()
            if row is None or row.person_ref != person_ref or self._is_revision(conn, did):
                return
            conn.execute(delete(draft_initiative).where(draft_initiative.c.draft_id == did))
            conn.execute(delete(goal_draft).where(goal_draft.c.id == did))
            audit_outcome(conn, did, "discarded", row.source)

    def reset(self) -> None:
        """Deletes rows, never files."""
        with self.engine.begin() as conn:
            conn.execute(delete(draft_revision))
            conn.execute(delete(draft_initiative))
            conn.execute(delete(goal_draft))
