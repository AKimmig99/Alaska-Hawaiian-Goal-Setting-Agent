"""The enterprise goals the cascade grounds on: outcomes, the L1 initiatives under them, and their
quarterly milestones (D23, DR25). Shaped around the capability, not around Smartsheet: the source
may yet be an Excel copy read through Graph (R63), and only the transport would change.

Job-called (DR26): a background refresh reads it with no person signed in, so no method takes a
user or a user token. People stay out by design: an accountable *role* title, never a name.

Every field is an assumption about Alaska's sheet until they name the real columns.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Protocol


@dataclass(frozen=True)
class Milestone:
    ref: str
    initiative_ref: str
    title: str
    quarter: str | None
    due: str | None  # YYYY-MM-DD
    status_label: str | None


@dataclass(frozen=True)
class L1Initiative:
    ref: str
    outcome_ref: str
    title: str
    description: str | None
    owning_division: str | None
    accountable_role: str | None  # a role title, never a person
    status_label: str | None
    finish: str | None
    milestones: tuple[Milestone, ...]


@dataclass(frozen=True)
class EnterpriseOutcome:
    ref: str
    title: str
    statement: str | None
    measure: str | None
    accountable_role: str | None
    status_label: str | None  # kept verbatim, not normalised
    initiatives: tuple[L1Initiative, ...]


@dataclass(frozen=True)
class SourceProvenance:
    source: str  # "smartsheet" | "graph-excel"
    source_ref: str
    source_name: str
    source_version: str
    source_modified_at: str | None
    retrieved_at: str
    mock: bool


@dataclass(frozen=True)
class RejectedRow:
    row_key: str
    reason: str  # counted and shown, never silently dropped


@dataclass(frozen=True)
class EnterprisePlan:
    plan_year: int
    outcomes: tuple[EnterpriseOutcome, ...]
    provenance: SourceProvenance
    rejected: tuple[RejectedRow, ...]

    def to_json(self) -> dict:
        return _camel(asdict(self))

    @staticmethod
    def from_json(d: dict) -> EnterprisePlan:
        p = d["provenance"]
        return EnterprisePlan(
            plan_year=d["planYear"],
            outcomes=tuple(
                EnterpriseOutcome(
                    o["ref"], o["title"], o.get("statement"), o.get("measure"), o.get("accountableRole"), o.get("statusLabel"),
                    tuple(
                        L1Initiative(
                            i["ref"], i["outcomeRef"], i["title"], i.get("description"), i.get("owningDivision"), i.get("accountableRole"),
                            i.get("statusLabel"), i.get("finish"),
                            tuple(Milestone(m["ref"], m["initiativeRef"], m["title"], m.get("quarter"), m.get("due"), m.get("statusLabel")) for m in i["milestones"]),
                        )
                        for i in o["initiatives"]
                    ),
                )
                for o in d["outcomes"]
            ),
            provenance=SourceProvenance(p["source"], p["sourceRef"], p["sourceName"], p["sourceVersion"], p.get("sourceModifiedAt"), p["retrievedAt"], p["mock"]),
            rejected=tuple(RejectedRow(r["rowKey"], r["reason"]) for r in d["rejected"]),
        )


class EnterpriseGoalsUnavailable(Exception):
    """The source couldn't be read; the last good snapshot stays and is marked stale."""


class EnterpriseGoalsSource(Protocol):
    def fetch_enterprise_plan(self, plan_year: int, last_version: str | None = None) -> EnterprisePlan | None:
        """The plan, or None when the source hasn't changed since `last_version`."""
        ...


def _to_camel(key: str) -> str:
    head, *rest = key.split("_")
    return head + "".join(w.title() for w in rest)


def _camel(value):
    if isinstance(value, dict):
        return {_to_camel(k): _camel(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_camel(v) for v in value]
    return value
