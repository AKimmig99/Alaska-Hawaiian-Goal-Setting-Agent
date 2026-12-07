"""SuccessFactors, as the rest of the app sees it: filed goals (the person's own and their team's)
and the reporting chain.

Built per request for the signed-in person (the client carries that person's token). Nothing here
is stored: filed goals are read live (or from the mock) and never copied into the database
(LLD-05); the person's revisions link to a goal by its opaque ref, `G<planId>-<goalId>`.

What SuccessFactors does not provide is shown as missing, not invented: there is no documented
property for Initiatives or for a submitted date, so `initiatives` is empty unless
SF_INITIATIVES_PROPERTY names one, and the card shows when the goal last changed instead.
"""

from __future__ import annotations

import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from ...coach.personas import get_persona
from ...rolecontext.model import ExistingGoal
from ..errors import ConnectorError
from . import odata
from .client import SuccessFactorsClient
from .domain import GoalPlan, OrgUser, RoleUser, SfGoal

# Refs the API accepts in a URL (a goal ref like G7-1001, or a SuccessFactors user id).
REF_PATTERN = re.compile(r"^[A-Za-z0-9-]{1,64}$")


@dataclass(frozen=True)
class FiledGoal:
    ref: str
    person_ref: str
    plan_year: int
    plan_name: str
    description: str
    category: str | None
    measure: str
    start_date: str
    due_date: str
    status: str
    initiatives: tuple[str, ...]  # from SF_INITIATIVES_PROPERTY; empty without it (no documented property)
    last_modified: str  # YYYY-MM-DD; SuccessFactors exposes no submitted date
    plan_id: int
    sf_id: int
    plan_start: str
    plan_due: str


class CareerRunwayUnavailable(Exception):
    """The goals couldn't be read. The UI says so plainly rather than showing zero."""


class CareerRunway(Protocol):
    """Read-only access to filed goals. There is deliberately no write method on this surface."""

    source: str
    source_label: str

    def goals_for(self, person_ref: str) -> list[FiledGoal]: ...
    def current_goals_for(self, person_ref: str) -> list[FiledGoal]: ...
    def goal(self, person_ref: str, ref: str) -> FiledGoal | None: ...


class ReadCache:
    """A short-lived cache of reads, keyed by who asked and what. Keeps a leader's page loads under
    the tenant-wide Goal_ budget. Errors are never cached."""

    def __init__(self, ttl_s: float = 60.0, clock: Callable[[], float] = time.monotonic) -> None:
        self.ttl = ttl_s
        self.clock = clock
        self._lock = threading.Lock()
        self._items: dict[tuple, tuple[float, object]] = {}

    def get_or(self, key: tuple, load: Callable[[], object]):
        now = self.clock()
        with self._lock:
            hit = self._items.get(key)
            if hit and hit[0] > now:
                return hit[1]
        value = load()
        with self._lock:
            self._items[key] = (now + self.ttl, value)
        return value

    def clear(self) -> None:
        with self._lock:
            self._items.clear()


def _iso(d) -> str:
    return d.isoformat() if d else ""


def to_filed(g: SfGoal, plan: GoalPlan, year: int) -> FiledGoal:
    return FiledGoal(
        ref=odata.goal_ref(g.plan_id, g.id),
        person_ref=g.user_id,
        plan_year=year,
        plan_name=plan.name,
        description=g.name,
        category=g.category,
        measure=g.metric or "",
        start_date=_iso(g.start),
        due_date=_iso(g.due),
        status=g.state_label or g.state or "",
        initiatives=g.initiatives,
        last_modified=g.last_modified.date().isoformat() if g.last_modified else "",
        plan_id=g.plan_id,
        sf_id=g.id,
        plan_start=_iso(plan.start),
        plan_due=_iso(plan.due),
    )


MAX_EXISTING_GOALS = 10
EXISTING_NAME_MAX = 200
EXISTING_DESCRIPTION_MAX = 400


def existing_goals(goals: list[FiledGoal], fields: tuple[str, ...] = ("name",)) -> tuple[ExistingGoal, ...]:
    """The explicit allow-list for what a goal may carry into a coach session (CON23): the Goal
    Description (SF `name`) and, only when `fields` includes "metric" (EXISTING_GOALS_FIELDS=name,metric), the
    Measure of Success (SF `metric`, the closest short text field; it is often updated with progress notes or
    manager remarks, so it stays off until Alaska confirms otherwise). Nothing else crosses: no state, % complete, rating, comment, achievement,
    date or id. Current-plan-year goals only (the caller passes `current_goals_for`)."""
    out: list[ExistingGoal] = []
    for g in goals:
        name = " ".join(g.description.split())[:EXISTING_NAME_MAX].strip()
        if not name:
            continue
        description = (" ".join(g.measure.split())[:EXISTING_DESCRIPTION_MAX].strip() or None) if "metric" in fields else None
        out.append(ExistingGoal(name=name, description=description))
        if len(out) == MAX_EXISTING_GOALS:
            break
    return tuple(out)


class SfCareerRunway:
    """The CareerRunway surface over the SuccessFactors client, for one signed-in person."""

    def __init__(
        self,
        client: SuccessFactorsClient,
        *,
        caller: str,
        live: bool,
        current_year: int,
        plan_ids: tuple[int, ...] = (),
        plan_years: dict[int, int] | None = None,
        cache: ReadCache | None = None,
        goal_fields: tuple[str, ...] = ("name",),
    ) -> None:
        self.client = client
        self.goal_fields = goal_fields
        self.caller = caller
        self.current_year = current_year
        self.plan_ids = plan_ids
        # Plan id -> plan year (SF_PLAN_YEARS). Plans aren't calendar years, so when it's given it
        # decides each plan's year and which plans are read at all; without it (mock) the year is
        # the plan's due year.
        self.plan_years = plan_years or {}
        self.cache = cache or ReadCache(ttl_s=0)
        self.source = "successfactors" if live else "mock"
        self.source_label = "Career Runway (SuccessFactors)" if live else "Mock Career Runway data"

    def _guard(self, load: Callable[[], object]):
        return guard(load)

    def plans(self) -> list[GoalPlan]:
        def load() -> list[GoalPlan]:
            plans = self.client.plans()
            if self.plan_ids:
                plans = [p for p in plans if p.id in self.plan_ids]
            if self.plan_years:
                plans = [p for p in plans if p.id in self.plan_years]
            return sorted(plans, key=lambda p: (self.plan_year(p), p.due or p.start, p.id), reverse=True)  # newest first

        return self._guard(lambda: self.cache.get_or((self.caller, "plans"), load))

    def plan_year(self, plan: GoalPlan) -> int:
        if self.plan_years:
            return self.plan_years[plan.id]
        return plan.due.year if plan.due else 0

    def _plan_goals(self, plan: GoalPlan, person_ref: str) -> list[FiledGoal]:
        def load() -> list[FiledGoal]:
            return [to_filed(g, plan, self.plan_year(plan)) for g in sorted(self.client.goals(plan.id, person_ref), key=lambda g: g.id)]

        return self._guard(lambda: self.cache.get_or((self.caller, "goals", plan.id, person_ref), load))

    def goals_for(self, person_ref: str) -> list[FiledGoal]:
        """Every filed goal for the person, newest period first, then SuccessFactors' order."""
        return [g for plan in self.plans() for g in self._plan_goals(plan, person_ref)]

    def current_goals_for(self, person_ref: str) -> list[FiledGoal]:
        return [g for plan in self.plans() if self.plan_year(plan) == self.current_year for g in self._plan_goals(plan, person_ref)]

    def role_user(self, person_ref: str) -> RoleUser | None:
        """Title, department, job code and career step, read as the signed-in person at session start."""
        return self._guard(lambda: self.client.role_user(person_ref))  # type: ignore[return-value]

    def session_goals_for(self, person_ref: str) -> tuple[ExistingGoal, ...]:
        """The current plan year's goals through the allow-list: all a coach session ever receives."""
        return existing_goals(self.current_goals_for(person_ref), self.goal_fields)

    def goal(self, person_ref: str, ref: str) -> FiledGoal | None:
        key = odata.parse_goal_ref(ref)
        if key is None:
            return None
        plan = next((p for p in self.plans() if p.id == key[0]), None)
        if plan is None:
            return None
        sf = self._guard(lambda: self.client.goal(*key))
        if sf is None or sf.user_id != person_ref:
            return None
        return to_filed(sf, plan, self.plan_year(plan))


# -- the reporting chain -------------------------------------------------------------------

GROUP_LABEL = "Department"


@dataclass(frozen=True)
class Group:
    id: str
    label: str


@dataclass(frozen=True)
class Member:
    ref: str
    first_name: str
    last_name: str
    initials: str
    role_title: str
    group_id: str
    # True for a person who is also a demo persona (Noor, Imani, Tamsin).
    demo_persona: bool


@dataclass(frozen=True)
class Team:
    manager_ref: str
    group_label: str
    groups: tuple[Group, ...]
    members: tuple[Member, ...]


def _slug(label: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-") or "other"


def _initials(first: str, last: str) -> str:
    return f"{first[:1]}{last.replace('de ', '')[:1]}".upper()


def to_member(u: OrgUser) -> Member:
    persona = get_persona(u.user_id)
    group = u.department or "Other"
    if persona is not None:
        # One source for a demo person's name and role: the persona.
        return Member(u.user_id, persona.first_name, persona.last_name, persona.initials, persona.role_title, _slug(group), True)
    first, last = u.first_name or "", u.last_name or ""
    return Member(u.user_id, first, last, _initials(first, last), u.title or "", _slug(group), False)


def guard(load: Callable[[], object]):
    """Connector failures, and replies we couldn't parse, become "unavailable" (503), never a 500."""
    try:
        return load()
    except ConnectorError as e:
        raise CareerRunwayUnavailable(e.code) from e
    except (ValueError, KeyError, TypeError) as e:
        raise CareerRunwayUnavailable("unreadable-reply") from e


class SfTeamDirectory:
    """Who reports to whom, read from SuccessFactors as the signed-in leader (S6, ADR-005).

    Visibility runs the full chain, walked through direct reports (cycle-guarded). Never stored:
    the org chart is read, not copied."""

    def __init__(self, client: SuccessFactorsClient, *, caller: str, cache: ReadCache | None = None) -> None:
        self.client = client
        self.caller = caller
        self.cache = cache or ReadCache(ttl_s=0)

    def _reports(self, user_id: str) -> list[OrgUser]:
        return guard(lambda: self.cache.get_or((self.caller, "reports", user_id), lambda: self.client.direct_reports(user_id)))  # type: ignore[return-value]

    def _chain_users(self, manager_ref: str) -> list[OrgUser]:
        out: list[OrgUser] = []
        seen = {manager_ref}
        queue = [manager_ref]
        while queue:
            for u in self._reports(queue.pop(0)):
                if u.user_id in seen:
                    continue
                seen.add(u.user_id)
                out.append(u)
                queue.append(u.user_id)
        return out

    def has_team(self, user_id: str) -> bool:
        return bool(self._reports(user_id))

    def team_for(self, manager_ref: str) -> Team | None:
        users = self._chain_users(manager_ref)
        if not users:
            return None
        labels: dict[str, str] = {}
        for u in users:  # group order: as SuccessFactors returns them
            labels.setdefault(_slug(u.department or "Other"), u.department or "Other")
        groups = tuple(Group(gid, label) for gid, label in labels.items())
        order = {g.id: i for i, g in enumerate(groups)}
        members = sorted((to_member(u) for u in users), key=lambda m: (order[m.group_id], m.last_name.lower(), m.first_name.lower()))
        return Team(manager_ref, GROUP_LABEL, groups, tuple(members))

    def chain_members(self, manager_ref: str) -> tuple[Member, ...]:
        team = self.team_for(manager_ref)
        return team.members if team else ()

    def member_in_chain(self, manager_ref: str, ref: str) -> Member | None:
        return next((m for m in self.chain_members(manager_ref) if m.ref == ref), None)
