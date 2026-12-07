"""What the scripted coach knows about each role family: the questions it asks, the answer chips
it offers, and the phrases those chips become inside a draft. The content is in
agent_config.yaml (`role_profiles`); this module turns it into the shapes the coach uses.

"{manager}" in a label or line is filled with the manager's first name.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Callable

from .agent_config import CONFIG

WORK_TYPES = tuple(CONFIG.goal_coach.work_types)
FOCUS_AREAS = tuple(CONFIG.goal_coach.focus_areas)


@dataclass(frozen=True)
class Choice:
    id: str
    label: str
    phrase: str


@dataclass(frozen=True)
class WorkTypeProfile:
    label: str
    description: str
    question: str
    kind: str  # "single" | "multi" (pick up to three)
    options: tuple[Choice, ...]
    text_placeholder: str


@dataclass(frozen=True)
class FocusProfile:
    label: str
    description: str
    question: str
    options: tuple[Choice, ...]
    text_placeholder: str


@dataclass(frozen=True)
class MeasureProfile:
    id: str
    label: str
    line: str  # lower-case clause that completes "By 31 December 2027, ..."
    method: str  # completes "Progress is checked through ..."
    data_type: str  # Alaska's own vocabulary, cited in the draft's provenance
    collection: str
    extra_initiatives: tuple[str, ...] = ()


@dataclass(frozen=True)
class RoleProfile:
    family: str
    work_types: dict[str, WorkTypeProfile]
    focus: dict[str, FocusProfile]
    suggested_focus: str
    measures: tuple[MeasureProfile, ...]
    # Career Runway initiatives each focus area connects to, by exact label.
    initiatives: dict[str, tuple[str, ...]]
    # Turns the chosen work into a phrase for the draft.
    work_clause: Callable[[str, list[str]], str]
    # How the measure's method reads in the draft, or None to use it as it is.
    progress_with_manager: str | None = None
    # Terms that must never appear in this role's drafts or coach messages.
    excluded_patterns: tuple[re.Pattern[str], ...] = field(default=())


def natural_join(items: list[str]) -> str:
    """"a", "a and b", "a, b and c"."""
    if len(items) <= 1:
        return items[0] if items else ""
    return f"{', '.join(items[:-1])} and {items[-1]}"


def _work_clause(rules: dict[str, str | dict[int, str]]) -> Callable[[str, list[str]], str]:
    """A work type's rule is a text, or texts by how many options were picked; else plain {work}."""

    def clause(type_: str, phrases: list[str]) -> str:
        rule = rules.get(type_, "{work}")
        if isinstance(rule, dict):
            rule = rule.get(len(phrases), "{work}")
        return rule.format(work=natural_join(phrases))

    return clause


def _choices(options) -> tuple[Choice, ...]:
    return tuple(Choice(o.id, o.label, o.phrase) for o in options)


def _profile(family: str, c) -> RoleProfile:
    return RoleProfile(
        family=family,
        work_types={
            t: WorkTypeProfile(w.label, w.description, w.question, w.kind, _choices(w.options), w.text_placeholder) for t, w in c.work_types.items()
        },
        focus={f: FocusProfile(x.label, x.description, x.question, _choices(x.options), x.text_placeholder) for f, x in c.focus.items()},
        suggested_focus=c.suggested_focus,
        measures=tuple(MeasureProfile(m.id, m.label, m.line, m.method, m.data_type, m.collection, tuple(m.extra_initiatives)) for m in c.measures),
        initiatives={k: tuple(v) for k, v in c.initiatives.items()},
        work_clause=_work_clause(c.work_clause),
        progress_with_manager=c.progress_with_manager,
        excluded_patterns=tuple(re.compile(x.pattern, re.I if x.ignore_case else 0) for x in c.excluded_patterns),
    )


PROFILES = {family: _profile(family, c) for family, c in CONFIG.role_profiles.items()}


def role_profile(family: str) -> RoleProfile:
    return PROFILES[family]


def focus_order(profile: RoleProfile) -> list[str]:
    """Focus areas in display order: the role's suggested focus first."""
    return [profile.suggested_focus, *[f for f in FOCUS_AREAS if f != profile.suggested_focus]]


def fill_manager(text: str, manager_first_name: str) -> str:
    return text.replace("{manager}", manager_first_name)
