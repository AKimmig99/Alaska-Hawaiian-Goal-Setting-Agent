"""The /api surface. The browser talks only to this. Outside services are reached only through
app/connectors, and only when a connector is configured live; by default every one is a mock."""

from __future__ import annotations

import re
import uuid
from dataclasses import replace

from fastapi import APIRouter, Depends, HTTPException, Request, Response

from ..careerrunway import REF_PATTERN, CareerRunway, CareerRunwayUnavailable
from ..connectors.grounding import connects_to
from ..coach.personas import DEFAULT_PERSONA_ID, PERSONAS, Persona
from .. import telemetry
from ..coach.live.state import create_live_session
from ..coach.role_context import load_session_context
from ..telemetry import audit
from ..telemetry.turns import side_events, turn_attributes
from ..coach.reflection import ReflectContext, create_reflection
from ..coach.reference import PLAN_YEAR
from ..coach.scripted import CoachFactory
from ..coach.smart_observations import SMART_CLOSING, observe_goal
from ..drafts import DraftError, DraftRepo, GoalIn, ProposalLink
from ..identity import current_persona, for_person, rate_limit, sf_session, signed_in_persona
from .maintenance import coach_available, not_in_maintenance, serving_mode
from ..patterns import find_threads
from ..revisions import RevisionRepo
from .schemas import (
    CreateSessionBody,
    EventRequest,
    GoalBody,
    ObservationsRequest,
    RevisionBody,
    filed_goal_json,
    observation_json,
    persona_json,
    role_card_json,
    session_json,
    thread_json,
    to_event,
)

router = APIRouter(prefix="/api", dependencies=[Depends(not_in_maintenance)])


def _repo(request: Request) -> DraftRepo:
    return request.app.state.drafts


@router.get("/health")
def health(request: Request) -> dict:
    mode = serving_mode(request)  # the kill switch's answer, so a probe sees a flip too
    return {"status": "ok", "coach": {"live": "claude_live", "scripted": "scripted_stub"}.get(mode, mode)}  # or coach_off | off


def _has_team(request: Request, persona: Persona) -> bool:
    """Read from SuccessFactors as that person. Live without sign-in, the demo people aren't real users, so no
    one has a team; with sign-in the session is the person's own."""
    session = sf_session(request)
    connectors = request.app.state.connectors
    if connectors.sf.live and session is None:
        return False
    try:
        return for_person(request, request.app.state.directory_for, persona.sf_user_id).has_team(persona.sf_user_id)
    except CareerRunwayUnavailable:
        return False


@router.get("/personas")
def personas(request: Request) -> dict:
    """The stubbed sign-in picker: four synthetic people."""
    # (With sign-in configured it is the signed-in person alone.)
    people = PERSONAS
    default = DEFAULT_PERSONA_ID
    if request.app.state.signin is not None:
        me = signed_in_persona(request)  # 401 without a session: the page goes to sign in
        people, default = [me], me.id
    return {
        "defaultPersonaId": default,
        "personas": [persona_json(p, _has_team(request, p)) for p in people],
        "coachMode": serving_mode(request),  # "scripted" | "live" | "coach_off": the header says which; coach_off disables the coach
    }


def _session_context(request: Request, persona: Persona, *, goals: bool = True):
    """Read as the signed-in person, never raises (a failed read is "no role description")."""
    state = request.app.state
    return load_session_context(persona, state.connectors.sf, state.role_contexts, state.role_aliases, goals=goals, session=sf_session(request))


@router.get("/role-context")
def role_context(request: Request, persona: Persona = Depends(current_persona)) -> dict:
    """The role card's title (from SuccessFactors) and which role description matched. No goals, no JD text."""
    return role_card_json(_session_context(request, persona, goals=False), persona)


DRAFT_ID = re.compile(r"[0-9a-f]{32}")


def _link(request: Request, persona: Persona, body: GoalBody | RevisionBody) -> ProposalLink | None:
    """What the audit log may say about the coach proposal a save names. Never raises, never blocks the save.

    The id must be well formed, the save a coach goal, and a draft_proposed row must carry the id (one query
    of the audit table). Then: linked if that row's session still exists and is this person's; proposed if the
    session is gone (a restart or a reset), so the proposal is proven but the person can't be checked any
    more; unverified if the session still exists and is someone else's. Anything else sent is "unverified";
    nothing sent is None."""
    if body.draft_id is None:
        return None
    draft_id = body.draft_id
    if isinstance(draft_id, str) and DRAFT_ID.fullmatch(draft_id) and body.source != "self":
        try:
            session_id = audit.proposal_session(draft_id)
        except Exception:  # noqa: BLE001 - never fail or block a save over the lookup
            session_id = None
        if session_id is not None:
            owner = request.app.state.sessions.owner_of(session_id)
            if owner == persona.id:
                return ProposalLink("linked", draft_id, session_id)
            if owner is None:
                return ProposalLink("proposed", draft_id, session_id)
    return ProposalLink("unverified")


@router.get("/drafts")
def list_drafts(request: Request, persona: Persona = Depends(current_persona)) -> dict:
    return {"drafts": _repo(request).list_for(persona.id)}


@router.put("/drafts/{draft_id}")
def put_draft(draft_id: str, body: GoalBody, request: Request, persona: Persona = Depends(current_persona)) -> dict:
    goal = GoalIn(
        description=body.description,
        category=body.category,
        measure=body.measure,
        start_date=body.start_date,
        due_date=body.due_date,
        status=body.status,
        initiatives=tuple(body.initiatives),
        source=body.source,
        position=body.position,
        order=tuple(body.order),
        link=_link(request, persona, body),
    )
    try:
        return _repo(request).upsert(persona.id, draft_id, goal)
    except DraftError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from e


@router.delete("/drafts/{draft_id}", status_code=204)
def delete_draft(draft_id: str, request: Request, persona: Persona = Depends(current_persona)) -> Response:
    _repo(request).delete(persona.id, draft_id)
    return Response(status_code=204)


CR_UNAVAILABLE = "Couldn't load your goals from Career Runway. Your drafts are unaffected."
NO_SUCH_GOAL = "No such goal in Career Runway."
PAST_READ_ONLY = "Past periods are read-only. Use it as a starting point for 2027 instead."


def _career_runway(request: Request, persona: Persona) -> CareerRunway:
    """Filed goals, read from SuccessFactors as the signed-in person (ADR-005)."""
    return for_person(request, request.app.state.career_runway_for, persona.sf_user_id)


def _revisions(request: Request) -> RevisionRepo:
    return request.app.state.revisions


@router.get("/career-runway/goals")
def career_runway_goals(request: Request, persona: Persona = Depends(current_persona)) -> dict:
    """Filed goals (read through the adapter, never stored) with the person's own revisions."""
    cr = _career_runway(request, persona)
    try:
        goals = cr.goals_for(persona.sf_user_id)
    except CareerRunwayUnavailable as e:
        raise HTTPException(status_code=503, detail=CR_UNAVAILABLE) from e
    revisions = _revisions(request).by_ref(persona.id)
    periods: dict[int, dict] = {}
    for g in goals:
        period = periods.setdefault(
            g.plan_year, {"planYear": g.plan_year, "planName": g.plan_name, "current": g.plan_year == PLAN_YEAR, "goals": []}
        )
        current = g.plan_year == PLAN_YEAR
        period["goals"].append(filed_goal_json(g, revisions.get(g.ref) if current else None))
    return {
        "source": cr.source,
        "sourceLabel": cr.source_label,
        "currentPlanYear": PLAN_YEAR,
        "periods": [periods[y] for y in sorted(periods, reverse=True)],
    }


PATTERNS_BASIS = "Matched on shared words in the Goal Description. Scripted, no AI model."


def _threads(request: Request, persona: Persona):
    try:
        goals = _career_runway(request, persona).goals_for(persona.sf_user_id)
    except CareerRunwayUnavailable as e:
        raise HTTPException(status_code=503, detail=CR_UNAVAILABLE) from e
    return find_threads(goals, persona.role_family, PLAN_YEAR)


@router.get("/career-runway/patterns")
def career_runway_patterns(request: Request, persona: Persona = Depends(current_persona)) -> dict:
    """Goals the signed-in person has come back to across periods. Only ever their own: there is
    no person parameter, and team views never call this (CON15)."""
    cr = _career_runway(request, persona)
    return {
        "source": cr.source,
        "sourceLabel": cr.source_label,
        "basis": PATTERNS_BASIS,
        "threads": [thread_json(t, PLAN_YEAR) for t in _threads(request, persona)],
    }


def _filed(request: Request, persona: Persona, ref: str):
    if not REF_PATTERN.match(ref):
        raise HTTPException(status_code=404, detail=NO_SUCH_GOAL)
    try:
        filed = _career_runway(request, persona).goal(persona.sf_user_id, ref)
    except CareerRunwayUnavailable as e:
        raise HTTPException(status_code=503, detail=CR_UNAVAILABLE) from e
    if filed is None:
        raise HTTPException(status_code=404, detail=NO_SUCH_GOAL)
    return filed


@router.put("/career-runway/goals/{ref}/revision")
def put_revision(ref: str, body: RevisionBody, request: Request, persona: Persona = Depends(current_persona)) -> dict:
    """Saves the person's revision here. The goal in Career Runway is not touched (R53)."""
    filed = _filed(request, persona, ref)
    if filed.plan_year != PLAN_YEAR:
        raise HTTPException(status_code=409, detail=PAST_READ_ONLY)
    goal = GoalIn(
        description=body.description,
        category=body.category,
        measure=body.measure,
        start_date=body.start_date,
        due_date=body.due_date,
        status=body.status,
        initiatives=tuple(body.initiatives),
        source=body.source,
        position=0,
        link=_link(request, persona, body),
    )
    try:
        return _revisions(request).save(persona.id, filed, goal)
    except DraftError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from e


@router.delete("/career-runway/goals/{ref}/revision", status_code=204)
def delete_revision(ref: str, request: Request, persona: Persona = Depends(current_persona)) -> Response:
    _revisions(request).discard(persona.id, ref)
    return Response(status_code=204)


@router.post("/demo/reset", status_code=204)
def reset(request: Request, persona: Persona = Depends(current_persona)) -> Response:
    """Clears every demo person's drafts, revisions and coach sessions (goals in Career Runway are
    read-only and stay as they are). The identity header is required so a
    plain cross-site form post (no preflight) can't trigger it."""
    del persona
    if not request.app.state.settings.demo_reset_enabled:
        raise HTTPException(status_code=404, detail="Not found.")  # off unless DEMO_RESET_ENABLED=1 (Settings.demo_reset_enabled)
    _repo(request).reset()
    request.app.state.sessions.clear()
    return Response(status_code=204)


NO_SUCH_PATTERN = "No such pattern."


@router.post("/coach/sessions", status_code=201, dependencies=[Depends(coach_available)])
def create_session(request: Request, body: CreateSessionBody | None = None, persona: Persona = Depends(current_persona)) -> dict:
    rate_limit(request, persona, "coach")
    coach_mode = serving_mode(request)  # the kill switch: live | scripted (coach_off and off never get here)
    initial = None
    if body is not None and body.reflect_on is not None:
        if not REF_PATTERN.match(body.reflect_on):
            raise HTTPException(status_code=404, detail=NO_SUCH_PATTERN)
        thread = next((t for t in _threads(request, persona) if t.id == body.reflect_on), None)
        if thread is None:
            raise HTTPException(status_code=404, detail=NO_SUCH_PATTERN)
        newest = thread.goals[-1]
        ctx = ReflectContext(
            thread_id=thread.id,
            plan_years=thread.plan_years,
            topic=thread.topic,
            newest_text=newest.description,
            current_ref=thread.current_ref,
            category=newest.category,
            initiatives=newest.initiatives,
        )
        initial = create_reflection(persona, ctx)
    elif coach_mode == "live":
        # Read once, as the person (SuccessFactors title and current goals, matched role description); the session
        # carries the result and the live coach sends it on. The scripted coach never uses it, so scripted sessions
        # make no SuccessFactors call at start (the role card has its own GET /api/role-context).
        ctx = _session_context(request, persona)
        initial = replace(create_live_session(persona), role_context=ctx.role_context, existing_goals=ctx.existing_goals)
    # session_started is written in the same transaction as the session it records: no unlogged session.
    store = request.app.state.sessions
    telemetry_id = telemetry.new_session_id()
    started = {"app.mode": initial.mode if initial is not None else "goal", "app.coach": coach_mode}
    with audit.transaction() as conn:
        audit.emit("session_started", started, conn=conn, session_id=telemetry_id)
        sid, session = store.create(persona, initial, telemetry_id, conn=conn)
    return {"session": session_json(sid, session, _connects(request, persona))}


def _connects(request: Request, persona: Persona) -> str | None:
    """A provenance line for drafts: the enterprise initiative the person's division owns."""
    connectors = request.app.state.connectors
    return connects_to(persona, connectors.snapshot("smartsheet"))


def _entry(request: Request, sid: str, persona: Persona):
    entry = request.app.state.sessions.get(sid, persona.id)
    if entry is None:
        raise HTTPException(status_code=404, detail="No such coach session.")
    return entry


@router.post("/coach/sessions/{sid}/events", dependencies=[Depends(coach_available)])
async def post_event(sid: str, body: EventRequest, request: Request, persona: Persona = Depends(current_persona)) -> dict:
    rate_limit(request, persona, "coach")
    try:
        return await _turn(sid, body, request, persona)
    except HTTPException as e:  # a refused turn (no such session, reset meanwhile, another tab): turn_failed, then the error as before
        audit.emit(
            "turn_failed",
            {"app.status_class": "5xx" if e.status_code >= 500 else "4xx", "error.type": "HTTPException"},
            session_id=telemetry.current_session_id(),  # None when the session isn't known
        )
        raise


async def _turn(sid: str, body: EventRequest, request: Request, persona: Persona) -> dict:
    entry = _entry(request, sid, persona)
    coach_mode = serving_mode(request)  # the kill switch, read for this turn: a flip to scripted takes the next one
    make_coach: CoachFactory = request.app.state.make_coach if coach_mode == request.app.state.coach_mode else request.app.state.make_scripted_coach
    before = entry.session
    coach = make_coach(body.pace)
    event = to_event(body.event)
    entry.turns += 1
    # Categories and counts only (G-12): see app/telemetry/allowlist.yaml. A no-op unless TELEMETRY_EXPORTER is set.
    turn_start = {"app.session_id": entry.telemetry_id, "app.turn_index": entry.turns, "app.mode": before.mode, "app.coach": coach_mode, "app.event": event.type}
    # A model call's span and audit row carry the session, and so does turn_failed if the turn raises
    # (the context lives as long as this request's task, so ContentFreeErrors still sees it).
    telemetry.session_context.set(entry.telemetry_id)
    # turn_completed is written when the span ends, from the attributes the span carries (audit log).
    with telemetry.span("coach.turn", turn_start, audit="turn_completed") as turn:
        after = await coach.respond(before, event, entry.make_id)
        changed = after is not before
        attrs = turn_attributes(before, after, getattr(coach, "last_outcome", None))
        turn.update(attrs)
        for name, event_attrs in side_events(attrs):
            audit.emit(name, event_attrs, session_id=entry.telemetry_id)  # fail open: never blocks the turn
        if changed:
            # Write back only if nothing moved while the coach was "thinking" (the session's version is unchanged).
            new_proposal = after.proposal is not None and after.proposal is not before.proposal
            if new_proposal:
                # A new draft is proposed: the server mints its id (the browser echoes it on save), and the
                # row commits with the write-back. Without the row the proposal doesn't happen.
                draft_id = uuid.uuid4().hex
                after = replace(after, proposal=replace(after.proposal, draft_id=draft_id))
            with audit.transaction() as conn:
                if new_proposal:
                    audit.emit("draft_proposed", {"app.draft_id": draft_id}, conn=conn, session_id=entry.telemetry_id)
                saved = request.app.state.sessions.save(entry, after, conn)
                if saved == "gone":
                    raise HTTPException(status_code=404, detail="No such coach session.")  # reset meanwhile
                if saved == "moved":
                    raise HTTPException(status_code=409, detail="This conversation moved on in another tab.")
    return {"session": session_json(sid, entry.session, _connects(request, persona)), "changed": changed}


@router.post("/observations")
def observations(body: ObservationsRequest, persona: Persona = Depends(current_persona)) -> dict:
    """The opt-in second look: observations in Alaska's words, never a score."""
    del persona  # identity required, not used
    obs = observe_goal(body.description, body.measure, body.due_date, body.category, body.initiatives)
    return {"observations": [observation_json(o) for o in obs], "closing": SMART_CLOSING}
