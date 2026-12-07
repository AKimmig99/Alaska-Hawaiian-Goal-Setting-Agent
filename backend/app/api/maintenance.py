"""The kill switch as the API sees it: the mode this request is served in, and the maintenance refusal.

`serving_mode` combines the switch (a database row, read through a short cache; app/killswitch.py) with what the process
was configured for (GOAL_COACH_MODE): live only if both say live; scripted on any doubt, including a failed read; off
when the switch says off. In `off` every data route answers 503 with a maintenance message before any code runs that
could call SuccessFactors or a model: the dependency is on the routers, ahead of identity and the handlers.

`coach_off` (an admin's switch) is narrower: only the coach is down. `coach_available` sits on every coach route and
answers 503 with COACH_OFF, ahead of identity, rate limits and the handler, so no session starts and no turn runs. The
live model client has its own gate too (web.py), so the model stays unreachable even from a route that forgot this.
"""

from __future__ import annotations

from fastapi import HTTPException, Request

from ..killswitch import COACH_DOWN, effective_mode

MAINTENANCE = "The goal coach is down for maintenance. Please try again later."
COACH_OFF = "The goal coach is turned off by an administrator. Your goals and drafts still work."
ALWAYS_UP = ("/api/health",)


def serving_mode(request: Request) -> str:
    """live | scripted | coach_off | off, for this request."""
    state = request.app.state
    return effective_mode(state.mode_store.current(), state.coach_mode)


def not_in_maintenance(request: Request) -> None:
    if request.url.path not in ALWAYS_UP and serving_mode(request) == "off":
        raise HTTPException(status_code=503, detail=MAINTENANCE, headers={"Retry-After": "300"})


def coach_available(request: Request) -> None:
    """The coach routes' gate: 503 when the coach is off (coach_off), as well as in maintenance (off)."""
    mode = serving_mode(request)
    if mode == "off":
        raise HTTPException(status_code=503, detail=MAINTENANCE, headers={"Retry-After": "300"})
    if mode in COACH_DOWN:
        raise HTTPException(status_code=503, detail=COACH_OFF, headers={"Retry-After": "300"})
