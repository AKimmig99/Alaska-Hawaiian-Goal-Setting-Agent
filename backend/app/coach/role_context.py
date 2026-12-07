"""Session start: what the coach knows about the person's role, read once as the signed-in person.

SuccessFactors gives the title, department, job code and career step (User) and the current plan
year's goals through an explicit allow-list (`existing_goals`: Goal Description and Measure of
Success, nothing else). The title is matched to a cleaned role description in `role_contexts`
(`app.rolecontext`, written by the refresh job). Unmatched, or any read that fails, means no role
context: the coach falls back to the role-family vocabulary exactly as before, and the session
start never fails because of it. Logs carry categories only (G-12): never a title, a goal or a
role description.

Job code, career step and department are for the role card; the model gets `role_context` and
`existing_goals` only.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from ..rolecontext.matching import match_role
from ..rolecontext.model import ExistingGoal, RoleContext
from .personas import Persona

log = logging.getLogger("goal_coach.role_context")

TITLE_MAX = 128
SECTION_MAX = 1500


@dataclass(frozen=True)
class SessionContext:
    sf_title: str | None
    department: str | None
    job_code: str | None
    career_step: str | None  # the role card only
    role_context: RoleContext | None
    existing_goals: tuple[ExistingGoal, ...]
    match_outcome: str  # "matched" | "unmatched"
    match_via: str | None  # "exact" | "alias" when matched
    unmatched_reason: str | None  # no_title | no_match | ambiguous | unusable
    jd_title: str | None
    jd_date: str | None  # YYYY-MM-DD


def _version(source_modified: str | None, fetched_at: str) -> str:
    return (source_modified or fetched_at or "")[:10]


def _cap(text: str | None, limit: int) -> str | None:
    return text[:limit] if text else None


def _category(e: BaseException) -> str:
    return type(e).__name__


def load_session_context(persona: Persona, sf_access: Any, repo: Any, aliases: Any, *, goals: bool = True, session: Any = None) -> SessionContext:
    """Never raises. `sf_access` builds the per-person adapter (`career_runway(user_id)`), so every
    read is as that person (CON18). `goals=False` skips the goal read (the role card needs none)."""
    user = None
    runway = None
    try:
        runway = sf_access.career_runway(persona.sf_user_id) if session is None else sf_access.career_runway(persona.sf_user_id, session)
        user = runway.role_user(persona.sf_user_id)
    except Exception as e:  # noqa: BLE001 - degrade, whatever the failure; the category is all that is logged
        log.warning("session context: role read failed: category=%s", _category(e))
    title = user.title if user is not None else None

    existing: tuple[ExistingGoal, ...] = ()
    if goals and user is not None and runway is not None:
        try:
            existing = runway.session_goals_for(persona.sf_user_id)
        except Exception as e:  # noqa: BLE001
            log.warning("session context: goal read failed: category=%s", _category(e))

    try:
        match = match_role(title, repo, aliases)
    except Exception as e:  # noqa: BLE001 - a store failure is "no role description", not a failed start
        log.warning("session context: role match failed: category=%s", _category(e))
        return SessionContext(title, user.department if user else None, user.job_code if user else None, user.career_step if user else None, None, existing, "unmatched", None, "no_match", None, None)

    rec = match.record if match.outcome == "matched" else None
    role = None
    if rec is not None and title:
        sections = rec.sections
        role = RoleContext(
            job_title=title[:TITLE_MAX],
            source_title=rec.display_title[:TITLE_MAX],
            source_version=_version(rec.source_modified, rec.fetched_at)[:32],
            summary=_cap(sections.get("summary"), SECTION_MAX),
            responsibilities=_cap(sections.get("responsibilities"), SECTION_MAX),
            skills=_cap(sections.get("skills"), SECTION_MAX),
        )
    matched = role is not None
    return SessionContext(
        sf_title=title,
        department=user.department if user else None,
        job_code=user.job_code if user else None,
        career_step=user.career_step if user else None,
        role_context=role,
        existing_goals=existing,
        match_outcome="matched" if matched else "unmatched",
        match_via=match.via if matched else None,
        unmatched_reason=None if matched else (match.reason or "no_match"),
        jd_title=role.source_title if role else None,
        jd_date=role.source_version if role else None,
    )
