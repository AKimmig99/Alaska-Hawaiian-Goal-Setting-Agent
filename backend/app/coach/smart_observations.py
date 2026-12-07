"""Observations against Alaska's SMART guide. Never a score, a count, a pass or a fail (CON19):
each element is either visibly present or "worth a look", with Alaska's own words as the note.
The notes are in agent_config.yaml (`smart`); the checks that pick between them are below."""

from __future__ import annotations

import re
from dataclasses import dataclass

from .agent_config import CONFIG
from .reference import ACTION_VERBS, SMART_ELEMENTS

SMART_CLOSING = CONFIG.smart.closing

_MONTHS = re.compile(
    r"\b(january|february|march|april|may|june|july|august|september|october|november|december|q[1-4]|quarter|mid-year|year-end)\b",
    re.I,
)
# Signals drawn from the guide's measurement data types.
_MEASURE_WORDS = re.compile(
    r"\b(accuracy|quality rates?|amounts? produced|revenue|costs? reduced|turnaround|timeliness|time saved|productivity|customer satisfaction|survey|scores?)\b",
    re.I,
)
_NUMBERS = re.compile(r"\d|%|\bpercent\b", re.I)


@dataclass(frozen=True)
class SmartObservation:
    letter: str
    name: str
    definition: str  # Alaska's definition, verbatim
    status: str  # "present" | "worth-a-look"
    note: str


def _element(letter: str) -> dict[str, str]:
    return next(e for e in SMART_ELEMENTS if e["letter"] == letter)


def _words(text: str) -> list[str]:
    return text.split()


def _opens_with_action_verb(text: str) -> bool:
    words = _words(text)
    if not words:
        return False
    first = re.sub(r"[^A-Za-z]", "", words[0]).lower()
    return bool(first) and any(v.lower() == first for v in ACTION_VERBS)


def observe_goal(description: str, measure: str, due_date: str, category: str | None, initiatives: list[str]) -> list[SmartObservation]:
    both = f"{description} {measure}"

    def make(letter: str, present: bool) -> SmartObservation:
        e = _element(letter)
        note = CONFIG.smart.notes[letter]
        return SmartObservation(letter, e["name"], e["definition"], "present" if present else "worth-a-look", note.present if present else note.offer.format(prompt=e.get("prompt", "")))

    return [
        make("S", _opens_with_action_verb(description) or len(_words(description)) >= 12),
        make("M", bool(_NUMBERS.search(both) or _MEASURE_WORDS.search(both))),
        make("A", True),
        make("R", category is not None or len(initiatives) > 0),
        make("T", due_date != "" or bool(_MONTHS.search(both))),
    ]
