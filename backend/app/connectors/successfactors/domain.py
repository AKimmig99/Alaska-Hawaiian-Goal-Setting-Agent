"""SuccessFactors as this app needs it: goal plans, goals and the reporting chain.

Shaped to SuccessFactors' own entities (GoalPlanTemplate, Goal_<planId>, User) so the live client
and the mock share one mapping. Every call acts as the signed-in person (ADR-005): the client is
built per person with that person's token provider, and nothing here can obtain a token by itself
(CON18).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Protocol


@dataclass(frozen=True)
class GoalPlan:  # GoalPlanTemplate
    id: int
    name: str
    start: date | None
    due: date | None
    default: bool | None


@dataclass(frozen=True)
class SfGoal:  # Goal_<planId>
    plan_id: int
    id: int
    user_id: str
    name: str  # Goal Description (not `desc`, a different property)
    metric: str | None  # Measure of Success
    category: str | None
    start: date | None
    due: date | None
    state: str | None
    state_label: str | None
    last_modified: datetime | None
    # Initiatives: the 2H 2026 guide documents no property for them, so they are read only from
    # the property SF_INITIATIVES_PROPERTY names (empty when there is none).
    initiatives: tuple[str, ...] = ()


@dataclass(frozen=True)
class NewGoal:
    user_id: str
    name: str
    metric: str
    category: str | None
    start: date | None
    due: date
    state: str


@dataclass(frozen=True)
class OrgUser:  # User
    user_id: str
    first_name: str | None
    last_name: str | None
    display_name: str | None
    title: str | None
    department: str | None
    division: str | None
    manager_id: str | None


@dataclass(frozen=True)
class RoleUser:  # User, the fields read at session start for the role card and the role match
    title: str | None
    department: str | None
    job_code: str | None
    career_step: str | None  # the role card only; never sent to the model


class GoalSource(Protocol):
    def plans(self) -> list[GoalPlan]: ...
    def goals(self, plan_id: int, user_id: str) -> list[SfGoal]: ...
    def goal(self, plan_id: int, goal_id: int) -> SfGoal | None: ...
    def create_goal(self, plan_id: int, new: NewGoal) -> SfGoal: ...  # the one write; never retried


class Directory(Protocol):
    def user(self, user_id: str) -> OrgUser | None: ...
    def manager_chain(self, user_id: str) -> list[OrgUser]: ...  # nearest first, at most 10
    def direct_reports(self, user_id: str) -> list[OrgUser]: ...
