"""Skill themes for the team insights heatmap.

SuccessFactors records no theme, so the tags are illustrative: a mock map keyed by goal ref
(G<planId>-<goalId>). How goals would be tagged for real (a picklist at filing, the coach's focus carried
through, or a classifier) is an open question. Personal growth never covers health or wellbeing:
that is special-category data and has no place in a manager's view.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from ..coach.reference import strip_annotations

THEMES_PATH = Path(__file__).with_name("mock-goal-themes.json")


@dataclass(frozen=True)
class Theme:
    id: str
    label: str
    description: str
    # Scripted support idea used in "Where upskilling could help most". Not a recommendation engine.
    support: str


THEMES: tuple[Theme, ...] = (
    Theme(
        "ai-data",
        "Technical — AI & data",
        "AI, machine learning and working with data, beyond the core craft",
        "A shared AI and data learning path, or a study group, could support several people at once.",
    ),
    Theme(
        "role-craft",
        "Technical — role craft",
        "The skills and knowledge of the job itself",
        "Peer-led refreshers on the job's own skills could reach several people at once.",
    ),
    Theme(
        "interpersonal",
        "Interpersonal",
        "Communication, feedback, de-escalation, teamwork",
        "A shared session on difficult conversations and giving feedback could support several people at once.",
    ),
    Theme(
        "leadership",
        "Leadership & mentoring",
        "Mentoring, leading by example, owning a standard",
        "Mentoring pairs could support the people growing as leaders.",
    ),
    Theme(
        "operational",
        "Operational & business outcomes",
        "On-time, reliability, cost, quality of the work",
        "Sharing what's working on the outcomes people chose could help several people at once.",
    ),
    Theme(
        "personal-growth",
        "Personal growth",
        "Courses, credentials and career direction",
        "Time and budget for courses and credentials could support people growing in their own direction.",
    ),
)

THEME_IDS: tuple[str, ...] = tuple(t.id for t in THEMES)
_BY_ID = {t.id: t for t in THEMES}


def theme(theme_id: str) -> Theme:
    return _BY_ID[theme_id]


def _load(path: Path = THEMES_PATH) -> dict[str, tuple[str, ...]]:
    raw = strip_annotations(json.loads(path.read_text(encoding="utf-8")))["themes"]
    out: dict[str, tuple[str, ...]] = {}
    for ref, ids in raw.items():
        unknown = [i for i in ids if i not in _BY_ID]
        if unknown:
            raise ValueError(f"{ref}: unknown theme {unknown!r}")
        out[ref] = tuple(ids)
    return out


GOAL_THEMES: dict[str, tuple[str, ...]] = _load()


def themes_for(goal_ref: str) -> tuple[str, ...]:
    return GOAL_THEMES.get(goal_ref, ())
