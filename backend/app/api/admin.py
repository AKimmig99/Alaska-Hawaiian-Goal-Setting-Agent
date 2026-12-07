"""The admin kill switch: an admin turns the goal coach off (and back on) for everyone, with no deployment.

    GET  /api/admin/coach-mode                                   the switch, what this replica serves, whether live is configured
    POST /api/admin/coach-mode   {"mode": "live" | "scripted" | "coach_off"}

- **Doesn't exist unless GOAL_COACH_ADMIN_GROUP is set** (the router isn't mounted: 404). The group is a PingFederate group; the
  claim that carries it is OIDC_GROUPS_CLAIM. Membership is decided at sign-in and kept as a yes/no on the session.
- **Authenticated, group-gated, CSRF-guarded.** 401 without a session, 403 without the group, 403 on a POST without the custom
  header and an allowed Origin (app/guard.py covers every state-changing /api request while sign-in is configured).
- **What an admin may set.** `coach_off`: nobody can use the coach and no model call is possible (coach routes 503, the live
  model client's own gate refuses); goals, drafts and team views keep working. `scripted`: the coach is on with no AI model.
  `live`: the AI coach, only if this deployment configured it (GOAL_COACH_MODE=live), else 409: a row never raises the app past
  its configuration. Never `off` (the operator's whole-app maintenance, CLI only), and nothing while `off` is set (409).
  Setting the value the switch already has is a 200 that writes nothing.
- **Not behind the maintenance gate**: an admin can still read the state while the coach is off.
- **Audited like the CLI**: the same `coach_mode_changed` event, written in the same transaction as the flip. The operator label is
  `sso-` plus eight hex digits of a SHA-256 of the user id: stable per person, and no user id in the audit log.
- This replica follows at once; the others within the cache window (Settings.coach_mode_cache_seconds, at most 30 s).
"""

from __future__ import annotations

import hashlib

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict

from ..auth_routes import current_session
from ..coach_mode import set_mode
from ..killswitch import ADMIN_MODES, effective_mode
from ..server_sessions import ServerSession

admin_router = APIRouter(prefix="/api/admin", include_in_schema=False)

MAINTENANCE_ON = "Operator maintenance is on for the whole app. It can only be changed by an operator (python -m app.coach_mode)."
LIVE_NOT_CONFIGURED = "The AI coach isn't configured in this deployment (GOAL_COACH_MODE=live), so it can't be turned on here."


class ModeBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: str


def _admin(request: Request) -> ServerSession:
    session = current_session(request)
    if session is None:
        raise HTTPException(status_code=401, detail="Sign in to continue.")
    if not session.data.get("admin"):
        raise HTTPException(status_code=403, detail="Not allowed.")
    return session


def _status(request: Request) -> dict:
    state = request.app.state
    store = state.mode_store
    with store.engine.connect() as conn:
        stored, updated_at = store.read_row(conn)
    mode = stored or store.default
    return {
        "mode": mode,
        "serving": effective_mode(store.current(), state.coach_mode),
        "liveConfigured": state.coach_mode == "live",
        "updatedAt": updated_at.isoformat(timespec="seconds") + "Z" if updated_at is not None else None,
    }


@admin_router.get("/coach-mode")
def coach_mode(request: Request) -> dict:
    _admin(request)
    return _status(request)


@admin_router.post("/coach-mode")
def set_coach_mode(body: ModeBody, request: Request) -> dict:
    session = _admin(request)
    if body.mode not in ADMIN_MODES:
        raise HTTPException(status_code=422, detail="mode must be live, scripted or coach_off.")
    state = request.app.state
    store = state.mode_store
    if body.mode == "live" and state.coach_mode != "live":
        raise HTTPException(status_code=409, detail=LIVE_NOT_CONFIGURED)
    with store.engine.connect() as conn:
        current = store.read(conn) or store.default
    if current == "off":
        raise HTTPException(status_code=409, detail=MAINTENANCE_ON)
    operator = "sso-" + hashlib.sha256((session.subject or "").encode()).hexdigest()[:8]
    set_mode(store, body.mode, operator)
    store.forget()  # this replica follows at once; the others within the cache window
    return _status(request)
