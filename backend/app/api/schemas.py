"""Request bodies (pydantic) and response shapes (camelCase JSON). Keep in step with
src/api/types.ts: there is no codegen, and tests/test_api.py checks the response key sets.

The coach's request models (EventRequest and its events, CreateSessionBody, ObservationsRequest)
are built from `io` in app/coach/agent_config.yaml, and so are RESPONSE_MODELS, the coach's
response shapes, which test_agent_config.py checks the JSON below against."""

from __future__ import annotations

import copy
import re
from typing import Annotated, Any, Literal, Optional, Union

from pydantic import BaseModel, ConfigDict, Field, create_model
from pydantic.alias_generators import to_camel, to_snake

from ..careerrunway import FiledGoal
from ..patterns import RecurringThread
from ..coach.agent_config import CONFIG, AgentConfigError
from ..coach.personas import Persona
from ..coach.goal_drafts import DraftProposal
from ..coach.smart_observations import SmartObservation
from ..coach.stage_sizing import stage_label, stage_name
from ..coach.role_context import SessionContext
from ..coach.state_machine import CoachEvent, CoachPrompt, CoachSession


ShortText = Annotated[str, Field(max_length=128)]
OptionId = Annotated[str, Field(max_length=64)]


class _In(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="forbid")


class GoalBody(_In):
    # No pydantic max on the two text fields: the handler rejects over-limit text with the same
    # "Shorten the ..." reason the UI shows. The request-size cap in web.py bounds the payload.
    description: str
    category: str | None = Field(default=None, max_length=128)
    measure: str = ""
    start_date: str = Field(default="", max_length=32)
    due_date: str = Field(default="", max_length=32)
    status: str = Field(default="Not Started", max_length=64)
    initiatives: list[ShortText] = Field(default_factory=list, max_length=8)
    source: Literal["self", "coach", "coach-edited"] = "self"
    # The coach proposal this goal came from (Proposal.draftId), echoed back; checked by the server, which
    # saves the goal whatever it holds (Any: a bad value is "unverified" in the audit log, never a 422).
    draft_id: Any = None
    position: int = Field(default=0, ge=0, le=100)
    order: list[ShortText] = Field(default_factory=list, max_length=10)


class RevisionBody(_In):
    # A revision of a filed goal: the same fields and limits as a draft, without its place in the list.
    description: str
    category: str | None = Field(default=None, max_length=128)
    measure: str = ""
    start_date: str = Field(default="", max_length=32)
    due_date: str = Field(default="", max_length=32)
    status: str = Field(default="Not Started", max_length=64)
    initiatives: list[ShortText] = Field(default_factory=list, max_length=8)
    source: Literal["self", "coach", "coach-edited"] = "self"
    draft_id: Any = None  # as GoalBody.draft_id


# -- models built from agent_config.yaml `io` --------------------------------------------------

_SCALARS: dict[str, type] = {"str": str, "int": int, "bool": bool}
_SPEC_KEYS = {"type", "values", "items", "max_length", "nullable", "default", "optional"}


def _spec(raw: str | dict, where: str) -> dict:
    spec = {"type": raw} if isinstance(raw, str) else dict(raw)
    unknown = set(spec) - _SPEC_KEYS
    if unknown or not isinstance(spec.get("type"), str):
        raise AgentConfigError(f"agent_config.yaml is not valid:\n  {where}: needs a type and only {sorted(_SPEC_KEYS)} (got {sorted(spec)})")
    return spec


def _type(spec: dict, where: str, shape: Any) -> Any:
    """The annotation for one field, without its own max_length/default (those go on the Field)."""
    t = spec["type"]
    listed = re.fullmatch(r"list\[(\w+)\]", t)
    if listed:
        return list[_type(_spec(listed.group(1), where), where, shape)]
    if t == "list":
        if "items" not in spec:
            raise AgentConfigError(f"agent_config.yaml is not valid:\n  {where}: a list needs items")
        item = _spec(spec["items"], f"{where}.items")
        base = _type(item, f"{where}.items", shape)
        return list[Annotated[base, Field(max_length=item["max_length"])] if "max_length" in item else base]
    if t == "literal":
        if not spec.get("values"):
            raise AgentConfigError(f"agent_config.yaml is not valid:\n  {where}: a literal needs values")
        return Literal[tuple(spec["values"])]
    if t in _SCALARS:
        return _SCALARS[t]
    return shape(t, where)


def _field(raw: str | dict, where: str, shape: Any, request: bool) -> tuple[Any, Any]:
    spec = _spec(raw, where)
    ann = _type(spec, where, shape)
    if spec.get("nullable"):
        ann = Optional[ann]
    kw: dict = {}
    if "max_length" in spec:
        kw["max_length"] = spec["max_length"]
    if request and "default" in spec:
        d = spec["default"]
        if isinstance(d, (list, dict)):  # a fresh copy per request, as default_factory=list did
            return ann, Field(default_factory=lambda d=d: copy.deepcopy(d), **kw)
        return ann, Field(default=d, **kw)
    if not request and spec.get("optional"):
        return ann, Field(default=None, **kw)  # may be left out, never null
    return ann, Field(**kw)


def _request_model(name: str, fields: dict, shape: Any, extra: dict | None = None) -> type[BaseModel]:
    out: dict = dict(extra or {})
    for wire, raw in fields.items():
        attr = to_snake(wire)
        if to_camel(attr) != wire:
            raise AgentConfigError(f"agent_config.yaml is not valid:\n  io.{name}.{wire}: write field names in camelCase")
        out[attr] = _field(raw, f"io.{name}.{wire}", shape, request=True)
    return create_model(name, __base__=_In, **out)


def _no_shapes(t: str, where: str) -> Any:
    raise AgentConfigError(f"agent_config.yaml is not valid:\n  {where}: unknown type '{t}'")


_events = tuple(
    _request_model(f"{name[0].upper()}{name[1:]}Event", fields, _no_shapes, {"type": (Literal[name], ...)}) for name, fields in CONFIG.io.events.items()
)
EventBody = Annotated[Union[_events], Field(discriminator="type")]


def _request_shape(t: str, where: str) -> Any:
    return EventBody if t == "event" else _no_shapes(t, where)


_requests = {name: _request_model(name, fields, _request_shape) for name, fields in CONFIG.io.requests.items()}
try:
    EventRequest = _requests["EventRequest"]
    CreateSessionBody = _requests["CreateSessionBody"]
    ObservationsRequest = _requests["ObservationsRequest"]
except KeyError as e:
    raise AgentConfigError(f"agent_config.yaml is not valid:\n  io.requests: missing {e}") from None


class _Out(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)  # a check: no coercion, no unknown keys


RESPONSE_MODELS: dict[str, type[BaseModel]] = {}


def _response_shape(t: str, where: str) -> Any:
    if t not in CONFIG.io.responses:
        return _no_shapes(t, where)
    if t not in RESPONSE_MODELS:
        RESPONSE_MODELS[t] = create_model(
            t, __base__=_Out, **{k: _field(raw, f"io.responses.{t}.{k}", _response_shape, request=False) for k, raw in CONFIG.io.responses[t].items()}
        )
    return RESPONSE_MODELS[t]


for _name in CONFIG.io.responses:
    _response_shape(_name, "io.responses")


def to_event(body: Any) -> CoachEvent:
    return CoachEvent(body.type, option_id=getattr(body, "option_id", None), option_ids=tuple(getattr(body, "option_ids", ())), text=getattr(body, "text", None))


def persona_json(p: Persona, has_team: bool) -> dict:
    return {
        "id": p.id,
        "firstName": p.first_name,
        "lastName": p.last_name,
        "initials": p.initials,
        "roleTitle": p.role_title,
        "roleFamily": p.role_family,
        "careerStep": p.career_step,  # shown on the role card only; the coach never says it
        "careerStage": p.career_stage,
        "careerStageName": stage_name(p.career_stage),
        "careerStageLabel": stage_label(p.career_stage),
        "division": p.division,
        "team": p.team,
        "base": p.base,
        "manager": {"firstName": p.manager.first_name, "lastName": p.manager.last_name, "title": p.manager.title},
        "illustrativeNote": p.illustrative_note,
        "hasTeam": has_team,
    }


def observation_json(o: SmartObservation) -> dict:
    return {"letter": o.letter, "name": o.name, "definition": o.definition, "status": o.status, "note": o.note}


def proposal_json(p: DraftProposal, connects: str | None = None) -> dict:
    out = {
        "description": p.description,
        "measure": p.measure,
        "category": p.category,
        "initiatives": list(p.initiatives),
        "startDate": p.start_date,
        "dueDate": p.due_date,
        "status": p.status,
        "sizingNote": p.sizing_note,
        "smart": [observation_json(o) for o in p.smart],
        # The enterprise connection is added here, not in the draft: the coach stays pure.
        "provenance": list(p.provenance) + ([connects] if connects else []),
        "variant": p.variant,
        "variantCount": p.variant_count,
        "generatedBy": p.generated_by,
    }
    if p.draft_id is not None:  # additive: the id the browser echoes back when this draft is saved
        out["draftId"] = p.draft_id
    return out


def prompt_json(p: CoachPrompt) -> dict:
    out: dict = {
        "question": p.question,
        "kind": p.kind,
        "options": [
            {"id": o.id, "label": o.label, **({"description": o.description} if o.description else {}), **({"tag": o.tag} if o.tag else {})}
            for o in p.options
        ],
        "allowText": p.allow_text,
        "textPlaceholder": p.text_placeholder,
    }
    if p.max is not None:
        out["max"] = p.max
    if p.text_max is not None:
        out["textMax"] = p.text_max
    return out


def session_json(sid: str, s: CoachSession, connects: str | None = None) -> dict:
    # `answers` stays on the server.
    return {
        "id": sid,
        "personaId": s.persona.id,
        "step": s.step,
        "variant": s.variant,
        "transcript": [{"id": m.id, "role": m.role, "text": m.text} for m in s.transcript],
        "prompt": prompt_json(s.prompt) if s.prompt else None,
        "proposal": proposal_json(s.proposal, connects) if s.proposal else None,
        "mode": s.mode,
        "reflection": (
            {
                "threadId": s.reflection.context.thread_id,
                "targetRef": s.reflection.context.current_ref,
                "planYears": list(s.reflection.context.plan_years),
            }
            if s.reflection
            else None
        ),
        # Only live-coach sessions carry this, so the UI can label them AI; scripted ones are unchanged.
        # After a handover to the scripted coach the turns are scripted, so the label goes too.
        **({"coach": "live"} if s.live is not None and not s.live.scripted_only else {}),
    }


def role_card_json(ctx: SessionContext, persona: Persona) -> dict:
    """The role card's two lines: the SuccessFactors title and the matched role description. Titles and
    dates only: no JD text, no goals, no job code (the model never sees those either)."""
    return {
        "title": ctx.sf_title or persona.role_title,
        "titleSource": "successfactors" if ctx.sf_title else "profile",
        "roleDescription": {"title": ctx.jd_title, "date": ctx.jd_date} if ctx.jd_title else None,
        "match": ctx.match_outcome,
        "via": ctx.match_via,
    }


def filed_goal_json(g: FiledGoal, revision: dict | None) -> dict:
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
        # SuccessFactors exposes no submitted date and no Initiatives property; the UI says so.
        "lastModified": g.last_modified,
        "planId": g.plan_id,
        "revision": revision,
    }


def thread_json(t: RecurringThread, current_year: int) -> dict:
    return {
        "id": t.id,
        "topic": t.topic,
        "planYears": list(t.plan_years),
        "consecutive": t.consecutive,
        "strength": t.strength,
        "currentRef": t.current_ref,
        "sharedWords": list(t.shared_words),
        "goals": [
            {
                "ref": g.ref,
                "planYear": g.plan_year,
                "planName": g.plan_name,
                "description": g.description,
                "status": g.status,
                "current": g.plan_year == current_year,
                "highlights": [list(span) for span in t.highlights[g.ref]],
            }
            for g in t.goals
        ],
    }
