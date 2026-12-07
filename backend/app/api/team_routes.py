"""/api/team: a people leader's view of their team's submitted goals, and the skill-theme heatmap.

Read-only, and only through SuccessFactors, as the signed-in leader: drafts and revisions stay
private to each person, and nothing here can show who has used the app or the coach (CON15).
Identity comes only from current_persona; a person without a team gets 403, and anyone outside the
leader's chain is a 404 so the response doesn't confirm they exist. The reporting chain is read
from SuccessFactors too (S6, ADR-005), so SuccessFactors enforces the scope.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request

from ..careerrunway import REF_PATTERN, CareerRunway, CareerRunwayUnavailable, FiledGoal
from ..coach.personas import Persona
from ..coach.reference import PLAN_YEAR, plan_name
from ..connectors.grounding import team_goals_for
from ..connectors.successfactors.adapt import Member, SfTeamDirectory, Team
from ..identity import current_persona, for_person
from .maintenance import not_in_maintenance
from ..team.insights import WHOLE, WHOLE_LABEL, ColumnIn, build_heatmap
from ..team.themes import themes_for
from .team_schemas import team_goal_json, team_person_json

team_router = APIRouter(prefix="/api/team", dependencies=[Depends(not_in_maintenance)])

LEADERS_ONLY = "Team views are for people leaders."
NOT_IN_TEAM = "That person isn't in your team."
TEAM_UNAVAILABLE = "Couldn't load your team's goals from Career Runway."


def _directory(request: Request, persona: Persona) -> SfTeamDirectory:
    return for_person(request, request.app.state.directory_for, persona.sf_user_id)


def require_team(request: Request, persona: Persona = Depends(current_persona)) -> Team:
    try:
        team = _directory(request, persona).team_for(persona.sf_user_id)
    except CareerRunwayUnavailable as e:
        raise HTTPException(status_code=503, detail=TEAM_UNAVAILABLE) from e
    if team is None:
        raise HTTPException(status_code=403, detail=LEADERS_ONLY)
    return team


def _cr(request: Request, persona: Persona) -> CareerRunway:
    """Team members' filed goals, read as the leader (SuccessFactors' role-based visibility)."""
    return for_person(request, request.app.state.career_runway_for, persona.sf_user_id)


def _current_goals(cr: CareerRunway, ref: str) -> list[FiledGoal]:
    try:
        return cr.current_goals_for(ref)
    except CareerRunwayUnavailable as e:
        raise HTTPException(status_code=503, detail=TEAM_UNAVAILABLE) from e


def _envelope(cr: CareerRunway) -> dict:
    return {"source": cr.source, "sourceLabel": cr.source_label, "planYear": PLAN_YEAR, "planName": plan_name()}


@team_router.get("")
def team(request: Request, t: Team = Depends(require_team), persona: Persona = Depends(current_persona)) -> dict:
    cr = _cr(request, persona)
    members = t.members
    counts = {m.ref: len(_current_goals(cr, m.ref)) for m in members}
    return {
        **_envelope(cr),
        "groupLabel": t.group_label,
        "groups": [{"id": g.id, "label": g.label, "people": sum(1 for m in members if m.group_id == g.id)} for g in t.groups],
        "people": [team_person_json(m, counts[m.ref]) for m in members],
    }


@team_router.get("/people/{ref}")
def team_person(ref: str, request: Request, t: Team = Depends(require_team), persona: Persona = Depends(current_persona)) -> dict:
    member: Member | None = next((m for m in t.members if m.ref == ref), None) if REF_PATTERN.match(ref) else None
    if member is None:
        raise HTTPException(status_code=404, detail=NOT_IN_TEAM)
    cr = _cr(request, persona)
    goals = _current_goals(cr, member.ref)
    return {**_envelope(cr), "person": team_person_json(member, len(goals)), "goals": [team_goal_json(g) for g in goals]}


@team_router.get("/insights")
def team_insights(request: Request, t: Team = Depends(require_team), persona: Persona = Depends(current_persona)) -> dict:
    cr = _cr(request, persona)
    people: list[tuple[Member, frozenset[str]]] = []
    for m in t.members:
        goals = _current_goals(cr, m.ref)
        if goals:  # the denominator is people with at least one submitted goal this period
            people.append((m, frozenset(th for g in goals for th in themes_for(g.ref))))
    whole = ColumnIn(WHOLE, WHOLE_LABEL, tuple((m.ref, th) for m, th in people))
    groups = [ColumnIn(g.id, g.label, tuple((m.ref, th) for m, th in people if m.group_id == g.id)) for g in t.groups]
    connectors = request.app.state.connectors
    unit_goals = team_goals_for(persona.division, persona.team, connectors.snapshot("graph"))
    return {
        "planYear": PLAN_YEAR,
        "planName": plan_name(),
        "basis": "people",
        **build_heatmap(whole, groups),
        # The leader's division and team goals (unit-level, never per person; source unconfirmed).
        "teamGoals": unit_goals,
    }
