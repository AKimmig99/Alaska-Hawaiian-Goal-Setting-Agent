"""Team- and division-level goals (the L2/L3 layer), from an Excel workbook on SharePoint.

An UNCONFIRMED source: Alaska said on calls that some goals "live in SharePoint in Excel files",
but the governed design says L2/L3 don't exist as data (R25) and plans an intake form instead
(FR31). The mock carries that caveat everywhere it's shown. Never individual goals: a person's and
their direct reports' goals come from SuccessFactors.

Job-called (no person signed in), so nothing here takes a user or a user token. Every field except
`source_url` and `source_modified` is an assumption until Alaska names the workbook's columns.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Protocol

from ..smartsheet.domain import RejectedRow, SourceProvenance, _camel


@dataclass(frozen=True)
class TeamGoal:
    source_ref: str  # opaque: "<driveItemId>:<sheet>:<row>"; never shown
    level: str  # "division" | "team"
    division: str
    team: str | None
    plan_year: int
    title: str
    description: str | None
    initiative: str | None  # one of the four Career Runway initiative labels, when present
    enterprise_outcome: str | None  # a ref into the enterprise plan (e.g. EO-01)
    last_reviewed: str | None
    source_url: str
    source_modified: str | None


@dataclass(frozen=True)
class TeamGoalsSnapshot:
    plan_year: int
    goals: tuple[TeamGoal, ...]
    provenance: SourceProvenance
    rejected: tuple[RejectedRow, ...]

    def to_json(self) -> dict:
        return _camel(asdict(self))

    @staticmethod
    def from_json(d: dict) -> TeamGoalsSnapshot:
        p = d["provenance"]
        return TeamGoalsSnapshot(
            plan_year=d["planYear"],
            goals=tuple(
                TeamGoal(
                    g["sourceRef"], g["level"], g["division"], g.get("team"), g["planYear"], g["title"], g.get("description"),
                    g.get("initiative"), g.get("enterpriseOutcome"), g.get("lastReviewed"), g["sourceUrl"], g.get("sourceModified"),
                )
                for g in d["goals"]
            ),
            provenance=SourceProvenance(p["source"], p["sourceRef"], p["sourceName"], p["sourceVersion"], p.get("sourceModifiedAt"), p["retrievedAt"], p["mock"]),
            rejected=tuple(RejectedRow(r["rowKey"], r["reason"]) for r in d["rejected"]),
        )

    def for_unit(self, division: str, team: str | None) -> list[TeamGoal]:
        return [g for g in self.goals if g.division == division and (g.level == "division" or (team is not None and g.team == team))]


class TeamGoalsUnavailable(Exception):
    """Not granted, moved, or throttled past the budget. The last good snapshot stays, marked stale."""


class TeamGoalsSource(Protocol):
    def fetch_snapshot(self, plan_year: int, last_etag: str | None = None) -> TeamGoalsSnapshot | None:
        """The goals, or None when the file is unchanged since `last_etag`."""
        ...
