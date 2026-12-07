"""Next-step drafts for the "Talk it through" reflection on a goal the person has come back to.

Deterministic templates per role family x angle. Every template keeps the stage note true:
every family's measures walk two teammates through the pattern. The
templates are in agent_config.yaml (`reflection.next_steps`).
"""

from __future__ import annotations

from dataclasses import dataclass

from .agent_config import CONFIG

ANGLES = tuple(CONFIG.reflection.angles)


@dataclass(frozen=True)
class Fill:
    goal: str  # "my goal to keep getting better at Python and Spark" or "this goal"
    manager: str
    year: int
    support: str  # one sentence, ending in a period


@dataclass(frozen=True)
class NextStep:
    description: str  # "{goal}", "{manager}" ... filled from Fill
    measure: str


NEXT_STEPS = {
    family: {angle: NextStep(n.description, n.measure) for angle, n in by_angle.items()} for family, by_angle in CONFIG.reflection.next_steps.items()
}


def goal_phrase(topic: str | None) -> str:
    """"my goal to keep getting better at Python and Spark", or "this goal" without a topic."""
    if not topic:
        return CONFIG.reflection.goal_phrase.no_topic
    keep_case = len(topic) > 1 and topic[1].isupper()  # an acronym, e.g. "SQL ..."
    return CONFIG.reflection.goal_phrase.topic.format(topic=topic if keep_case else topic[0].lower() + topic[1:])
