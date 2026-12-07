"""/api/grounding and /api/connectors/status.

Grounding is what the person's goals can connect to: enterprise outcomes and L1 initiatives
(Smartsheet snapshot) and their division's and team's goals (Graph snapshot). Both are read from
snapshots the refresh job wrote; the web process never calls Smartsheet or Graph. Status says per
connector whether it is mock or live and when it last refreshed; never hosts, ids or tokens.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from ..coach.personas import Persona
from ..connectors.grounding import grounding_for
from ..identity import current_persona
from .maintenance import not_in_maintenance

connector_router = APIRouter(prefix="/api", dependencies=[Depends(not_in_maintenance)])


@connector_router.get("/grounding")
def grounding(request: Request, persona: Persona = Depends(current_persona)) -> dict:
    connectors = request.app.state.connectors
    return {
        **grounding_for(persona, connectors.snapshot("smartsheet"), connectors.snapshot("graph")),
        "sources": connectors.status(),
    }


@connector_router.get("/connectors/status")
def connectors_status(request: Request) -> dict:
    return {"connectors": request.app.state.connectors.status()}
