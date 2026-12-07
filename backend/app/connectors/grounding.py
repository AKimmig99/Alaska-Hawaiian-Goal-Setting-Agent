"""What "Where your goals connect" shows: the enterprise outcomes, the L1 initiatives in the person's
division, and their division's and team's goals. Pure: built from the two snapshots.

Joins are by division and team name, which is free text across three systems and an assumption
until Alaska names the real keys. No people: accountable roles only, never names.
"""

from __future__ import annotations

from ..coach.personas import Persona


def _mock(snapshot: dict) -> bool:
    """Mock unless the snapshot says live: the same field connector status reads."""
    return snapshot.get("mode") != "live"


def _initiative_json(i: dict) -> dict:
    return {
        "ref": i["ref"],
        "title": i["title"],
        "description": i.get("description"),
        "division": i.get("owningDivision"),
        "accountableRole": i.get("accountableRole"),
        "statusLabel": i.get("statusLabel"),
        "finish": i.get("finish"),
        "milestones": [{"ref": m["ref"], "title": m["title"], "quarter": m.get("quarter"), "due": m.get("due"), "statusLabel": m.get("statusLabel")} for m in i.get("milestones", [])],
    }


def enterprise_for(division: str, snapshot: dict | None) -> dict:
    if not snapshot:
        return {"available": False, "outcomes": [], "rejectedRows": 0}
    outcomes = []
    for o in snapshot.get("outcomes", []):
        mine = [_initiative_json(i) for i in o.get("initiatives", []) if i.get("owningDivision") == division]
        outcomes.append(
            {
                "ref": o["ref"],
                "title": o["title"],
                "measure": o.get("measure"),
                "accountableRole": o.get("accountableRole"),
                "statusLabel": o.get("statusLabel"),
                "initiatives": mine,
            }
        )
    return {"available": True, "mock": _mock(snapshot), "planYear": snapshot.get("planYear"), "outcomes": outcomes, "rejectedRows": len(snapshot.get("rejected", []))}


def team_goals_for(division: str, team: str | None, snapshot: dict | None) -> dict:
    if not snapshot:
        return {"available": False, "goals": []}
    goals = [
        {
            "level": g["level"],
            "division": g["division"],
            "team": g.get("team"),
            "title": g["title"],
            "description": g.get("description"),
            "initiative": g.get("initiative"),
            "enterpriseOutcome": g.get("enterpriseOutcome"),
            "lastReviewed": g.get("lastReviewed"),
            "sourceUrl": g.get("sourceUrl"),
        }
        for g in snapshot.get("goals", [])
        if g["division"] == division and (g["level"] == "division" or (team is not None and g.get("team") == team))
    ]
    return {"available": True, "mock": _mock(snapshot), "planYear": snapshot.get("planYear"), "goals": goals, "sourceModified": (snapshot.get("provenance") or {}).get("sourceModifiedAt")}


def grounding_for(persona: Persona, enterprise: dict | None, team: dict | None) -> dict:
    return {
        "division": persona.division,
        "team": persona.team,
        "enterprise": enterprise_for(persona.division, enterprise),
        "teamGoals": team_goals_for(persona.division, persona.team, team),
    }


def connects_to(persona: Persona, enterprise: dict | None) -> str | None:
    """One provenance line for a coach draft: the first L1 initiative in the person's division.
    Says "mock" from the snapshot's own mode, like the chips and the status."""
    if not enterprise:
        return None
    mock = _mock(enterprise)
    for o in enterprise.get("outcomes", []):
        for i in o.get("initiatives", []):
            if i.get("owningDivision") == persona.division:
                return f"Connects to: {i['title']} ({'mock ' if mock else ''}enterprise plan)"
    return None
