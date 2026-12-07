"""Career Runway goals: what SuccessFactors holds for a person, read through the SuccessFactors
connector (app/connectors/successfactors). Kept as a stable import path for the rest of the app."""

from ..connectors.successfactors.adapt import REF_PATTERN, CareerRunway, CareerRunwayUnavailable, FiledGoal

__all__ = ["REF_PATTERN", "CareerRunway", "CareerRunwayUnavailable", "FiledGoal"]
