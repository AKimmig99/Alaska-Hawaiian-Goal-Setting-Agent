"""The live coach's marker on a session. No model client here, so the routes and the state machine
can name it without importing the SDK."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ..personas import Persona
    from ..state_machine import CoachSession


@dataclass(frozen=True)
class LiveState:
    # Who wrote the last turn: "live" (the model) or "scripted" (the fallback). A scripted turn can be
    # continued by the scripted state machine; a live one can only be re-asked.
    last_turn: str | None = None
    # Live turns that failed in a row since the last good one (each re-asked the question).
    failures: int = 0
    # Set after HANDOVER_AFTER failures in a row: the scripted coach runs the rest of the interview.
    scripted_only: bool = False


def create_live_session(persona: Persona) -> CoachSession:
    """A goal-coach session the live coach owns (its JSON carries `coach: "live"`)."""
    from ..state_machine import CoachSession  # runtime import: state_machine names LiveState for typing only

    return CoachSession(persona=persona, live=LiveState())
