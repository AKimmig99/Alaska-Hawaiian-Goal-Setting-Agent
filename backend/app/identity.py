"""Who is calling. Two ways, never both:

- **Sign-in configured** (OIDC_MODE=live|mock, app/signin.py): the person is whoever the server-side session
  says (the `__Host-` cookie, app/auth_routes.py). The user id in the session is the PeopleSoft / SuccessFactors id the
  provider sent. `X-Demo-Persona` is **refused** (400), in every coach mode and every environment: a demo header
  must never stand in for a signed-in person. Per-user rate limits apply here.
- **Sign-in not configured**: the demo picks a synthetic persona with the `X-Demo-Persona` header; there is no
  real person. When SuccessFactors is configured live, that header is refused too (503): a live read must act as a real,
  signed-in person (ADR-005). `npm run connectors:ping -- --as <sfUserId>` is then the only way to exercise live
  SuccessFactors.

The signed-in person's SuccessFactors session (their id, this sign-in's id, its end) is put on `request.state.sf_session`
so every SuccessFactors read goes out as that person.
"""

from __future__ import annotations

from fastapi import Header, HTTPException, Request

from .auth_routes import current_session, sf_session_of
from .coach.personas import Persona, get_persona
from .pilot import resolve_person
from .connectors.successfactors.provider import SfSession

LIVE_NEEDS_SSO = (
    "SuccessFactors is configured live, so the demo persona switch is off: a live read must act as the "
    "signed-in person, and sign-in (OIDC) isn't configured. Use `npm run connectors:ping -- --as <userId>` to test the connection."
)
PERSONA_HEADER_REFUSED = "The demo persona header isn't accepted when sign-in is configured."
SIGN_IN = "Sign in to continue."
NOT_IN_PILOT = "Your account isn't part of this pilot."
RATE_LIMITED = "Too many requests. Try again in {seconds} seconds."


def sf_live(request: Request) -> bool:
    connectors = getattr(request.app.state, "connectors", None)
    return bool(connectors and connectors.sf.live)


def sf_session(request: Request) -> SfSession | None:
    """The signed-in person's SuccessFactors session, or None (the demo, which has none)."""
    return getattr(request.state, "sf_session", None)


def for_person(request: Request, factory, user_id: str):
    """`factory(user_id)`, or `factory(user_id, session)` when the person is signed in: the SuccessFactors adapter
    (app.state.career_runway_for / directory_for) then reads with their own session, not a stub."""
    session = sf_session(request)
    return factory(user_id) if session is None else factory(user_id, session)


def rate_limit(request: Request, persona: Persona, action: str) -> None:
    """429 when this person is over the configured limit for `action` (counted in the shared database, so across replicas)."""
    limiter = getattr(request.app.state, "rate_limiter", None)
    if limiter is None:
        return
    wait = limiter.check(action, persona.id)
    if wait is not None:
        raise HTTPException(status_code=429, detail=RATE_LIMITED.format(seconds=int(wait)), headers={"Retry-After": str(int(wait))})


def signed_in_persona(request: Request) -> Persona:
    """The signed-in person (sign-in configured). 401 without a live session, 403 when they aren't in the pilot."""
    cfg = request.app.state.signin
    session = current_session(request)
    if session is None:
        raise HTTPException(status_code=401, detail=SIGN_IN)
    persona = resolve_person(cfg, request.app.state.pilot, session.subject or "", session.data.get("name"))  # checked on every request
    if persona is None:
        raise HTTPException(status_code=403, detail=NOT_IN_PILOT)
    request.state.sf_session = sf_session_of(session, cfg)
    return persona


def current_persona(request: Request, x_demo_persona: str | None = Header(default=None)) -> Persona:
    if getattr(request.app.state, "signin", None) is not None:
        if x_demo_persona is not None:  # present at all, even empty: sign-in is configured, the demo header is dead
            raise HTTPException(status_code=400, detail=PERSONA_HEADER_REFUSED)
        persona = signed_in_persona(request)
        rate_limit(request, persona, "api")
        return persona
    persona = get_persona(x_demo_persona or "")
    if persona is None:
        raise HTTPException(status_code=401, detail="Choose a demo person first.")
    if sf_live(request):
        raise HTTPException(status_code=503, detail=LIVE_NEEDS_SSO)
    return persona
