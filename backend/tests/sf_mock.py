"""Test helper (not a test module): the SuccessFactors connector in mock mode, as the tests need it.

Reads go through the real client, token signer and OData parsing, over the in-process fake.
"""

from __future__ import annotations

from functools import lru_cache

from app.coach.reference import PLAN_YEAR
from app.connectors.config import load_sf
from app.connectors.successfactors.adapt import FiledGoal, SfCareerRunway, SfTeamDirectory
from app.connectors.successfactors.web import SuccessFactorsAccess


@lru_cache(maxsize=1)
def access() -> SuccessFactorsAccess:
    return SuccessFactorsAccess(load_sf({}), current_year=PLAN_YEAR)


def career_runway(caller: str) -> SfCareerRunway:
    return access().career_runway(caller)


def directory(caller: str) -> SfTeamDirectory:
    return access().directory(caller)


class OwnGoals:
    """Each person reading their own goals, as the app does for My goals."""

    source = "mock"

    def goals_for(self, person: str) -> list[FiledGoal]:
        return career_runway(person).goals_for(person)

    def current_goals_for(self, person: str) -> list[FiledGoal]:
        return career_runway(person).current_goals_for(person)

    def goal(self, person: str, ref: str) -> FiledGoal | None:
        return career_runway(person).goal(person, ref)


own = OwnGoals()
