"""Response shapes for /api/team (camelCase JSON). Keep in step with src/api/types.ts.

A team goal is built here, not with filed_goal_json: that one carries the person's revision,
which is private draft data a manager never sees. Skill-theme tags stay inside the aggregation
(team/insights.py) and are never sent per person: with them, a leader could rebuild every hidden
heatmap cell from the roster.
"""

from __future__ import annotations

from ..careerrunway import FiledGoal
from ..connectors.successfactors.adapt import Member


def team_person_json(m: Member, submitted_goals: int) -> dict:
    return {
        "ref": m.ref,
        "firstName": m.first_name,
        "lastName": m.last_name,
        "initials": m.initials,
        "roleTitle": m.role_title,
        "groupId": m.group_id,
        "submittedGoals": submitted_goals,
        "demoPersona": m.demo_persona,
    }


def team_goal_json(g: FiledGoal) -> dict:
    return {
        "ref": g.ref,
        "planYear": g.plan_year,
        "planName": g.plan_name,
        "description": g.description,
        "category": g.category,
        "measure": g.measure,
        "startDate": g.start_date,
        "dueDate": g.due_date,
        "status": g.status,
        "initiatives": list(g.initiatives),
        "lastModified": g.last_modified,
    }
