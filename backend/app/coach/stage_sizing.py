"""Sizing is at career STAGE level only. The framework cannot tell one step from another
(DR20), so nothing here ever names a step. The stage names, which framework line characterizes
each stage, and the sizing wording are in agent_config.yaml (`stages`, `stage_text`)."""

from __future__ import annotations

from .agent_config import CONFIG
from .reference import stage

_STAGES = CONFIG.stages
_TEXT = CONFIG.stage_text
STAGE_NAMES = {sid: s.name for sid, s in _STAGES.items()}


def stage_name(stage_id: str) -> str:
    return STAGE_NAMES[stage_id]


def stage_label(stage_id: str) -> str:
    return _TEXT.label.format(stage=STAGE_NAMES[stage_id])


def stage_quote(stage_id: str) -> str | None:
    """One verbatim line from Alaska's career framework that characterizes the stage, or None."""
    q = _STAGES[stage_id].quote
    if q is None:
        return None
    lines = stage(stage_id)[q.list]
    return lines[q.index] if len(lines) > q.index else None


def sizing_why(stage_id: str, family: str) -> str | None:
    """How a draft reflects the stage. Must stay true of every draft template for that stage."""
    why = _STAGES[stage_id].sizing_why
    return why[family] if why is not None else None


def sizing_note(stage_id: str, family: str) -> str | None:
    """"It's sized for Core-stage work: ..." or None when the framework has nothing to quote."""
    quote = stage_quote(stage_id)
    why = sizing_why(stage_id, family)
    if not quote or not why:
        return None
    template = _TEXT.sizing_note_asks if quote.endswith("?") else _TEXT.sizing_note_describes
    return template.format(stage=STAGE_NAMES[stage_id], quote=quote, why=why)
