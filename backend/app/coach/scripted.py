"""The coach seam. `GoalCoach` is what the API talks to; `ScriptedCoach` is the only
implementation in this POC. A future live client for an approved model service would implement
the same protocol, server-side, behind the same routes. There are no model calls here.
"""

from __future__ import annotations

import asyncio
from typing import Awaitable, Callable, Protocol

from .agent_config import CONFIG
from .reflection import reflect_step
from .state_machine import CoachEvent, CoachSession, MakeId, coach_step, default_latency

Delay = Callable[[int], Awaitable[None]]
Latency = Callable[[CoachSession, CoachSession], int]


class GoalCoach(Protocol):
    async def respond(self, session: CoachSession, event: CoachEvent, make_id: MakeId) -> CoachSession:
        """The next session. Returns the same object when the event is not valid here."""
        ...


async def sleep_ms(ms: int) -> None:
    await asyncio.sleep(ms / 1000)


async def no_delay(_ms: int) -> None:
    return None


class ScriptedCoach:
    """The deterministic stub, with a simulated pause so the demo feels conversational."""

    def __init__(self, delay: Delay = sleep_ms, latency: Latency = default_latency) -> None:
        self._delay = delay
        self._latency = latency

    async def respond(self, session: CoachSession, event: CoachEvent, make_id: MakeId) -> CoachSession:
        step = reflect_step if session.mode == "reflect" else coach_step
        nxt = step(session, event, make_id)
        if nxt is session:
            return session
        await self._delay(self._latency(nxt, session))
        return nxt


# How fast the coach replies for people who prefer reduced motion: a short, fixed pause.
REDUCED_MOTION_LATENCY_MS = CONFIG.pace.reduced_motion_ms

CoachFactory = Callable[[str], GoalCoach]


def scripted_coach_factory(delay_enabled: bool) -> CoachFactory:
    """Builds the coach for one reply at the requested pace ("normal" | "reduced").

    The routes depend only on this factory and the GoalCoach protocol, so swapping in a live
    implementation later changes this function and nothing else."""
    delay = sleep_ms if delay_enabled else no_delay

    def make(pace: str) -> GoalCoach:
        latency: Latency = (lambda _n, _p: REDUCED_MOTION_LATENCY_MS) if pace == "reduced" else default_latency
        return ScriptedCoach(delay=delay, latency=latency)

    return make
