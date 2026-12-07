"""Composes a goal draft from the person's answers. Deterministic: templates per role family x
focus area x variant, filled with phrases from role_profiles.py. No model calls. The templates
and wording are in agent_config.yaml (`goal_templates`, `goal_coach.draft`).

Every template is first person and sized to the person's career STAGE (never step). The stage
note in stage_sizing.py must stay true of every template: Core-stage drafts share what works with
the team; later stages walk teammates through the pattern.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace

from .agent_config import CONFIG
from .goal_form import plan_end, plan_start
from .personas import Persona
from .reference import INITIATIVES, PLAN_YEAR
from .role_profiles import MeasureProfile, fill_manager, role_profile
from .smart_observations import SmartObservation, observe_goal
from .stage_sizing import sizing_note, stage_name

# The longest free-text answer the coach takes. The composer shows the same limit, so nothing the
# person types is ever shortened behind their back.
FREE_TEXT_MAX = CONFIG.limits.free_text_max
_DRAFT = CONFIG.goal_coach.draft


@dataclass(frozen=True)
class CoachAnswers:
    work_type: str | None = None
    work_ids: tuple[str, ...] = ()
    work_text: str | None = None
    focus: str | None = None
    focus_id: str | None = None
    focus_text: str | None = None
    measure_id: str | None = None
    measure_text: str | None = None

    def with_(self, **changes: object) -> "CoachAnswers":
        return replace(self, **changes)  # type: ignore[arg-type]


@dataclass(frozen=True)
class DraftProposal:
    description: str
    measure: str
    category: str
    initiatives: tuple[str, ...]
    start_date: str
    due_date: str
    status: str
    sizing_note: str | None  # "It's sized for Core-stage work: ..." or None
    smart: tuple[SmartObservation, ...]
    provenance: tuple[str, ...]
    variant: int  # 0-based
    variant_count: int
    generated_by: str = field(default="scripted_stub")
    # Minted by the route when the coach proposes this draft (a random id, never by the pure coach), so a
    # saved goal can name the proposal it came from in the audit log (Art 14). None until then.
    draft_id: str | None = None


CATEGORY_BY_FOCUS = dict(_DRAFT.category_by_focus)


@dataclass(frozen=True)
class Ctx:
    work: str
    moment: str
    year: int
    manager: str
    measure_line: str
    progress: str


@dataclass(frozen=True)
class Template:
    description: str  # "{work}", "{moment}" ... filled from Ctx
    measure: str


TEMPLATES = {
    family: {focus: tuple(Template(t.description, t.measure) for t in ts) for focus, ts in by_focus.items()}
    for family, by_focus in CONFIG.goal_templates.items()
}

_SPACES = re.compile(r"\s+")
_TRAILING = re.compile(r"[\s.,;:!?]+$")


def normalize_free_text(text: str) -> str:
    """Tidy free text so it reads inside a sentence: collapse spaces and drop trailing punctuation.

    The person's own words keep their case ("Seattle", "SEA") and are never shortened here: the
    composer caps input at FREE_TEXT_MAX, and longer text is rejected rather than cut.
    """
    return _TRAILING.sub("", _SPACES.sub(" ", text).strip())


def _free_text_measure(text: str) -> MeasureProfile:
    own = _DRAFT.own_measure
    return MeasureProfile(
        id="own",
        label=text,
        line=own.line.format(text=text),
        method=own.method,
        data_type=own.data_type,
        collection=own.collection,
    )


def resolve_measure(persona: Persona, answers: CoachAnswers) -> MeasureProfile | None:
    """The measure profile the answers point at, or None if none chosen yet."""
    if answers.measure_text:
        return _free_text_measure(answers.measure_text)
    return next((m for m in role_profile(persona.role_family).measures if m.id == answers.measure_id), None)


def ready_to_draft(a: CoachAnswers) -> bool:
    return (
        a.work_type is not None
        and (len(a.work_ids) > 0 or bool(a.work_text))
        and a.focus is not None
        and (a.focus_id is not None or bool(a.focus_text))
        and (a.measure_id is not None or bool(a.measure_text))
    )


def compose_draft(persona: Persona, answers: CoachAnswers, variant: int) -> DraftProposal:
    if not ready_to_draft(answers):
        raise ValueError("compose_draft: answers incomplete")
    profile = role_profile(persona.role_family)
    work_type = answers.work_type
    focus = answers.focus
    assert work_type is not None and focus is not None
    manager = persona.manager.first_name

    work_options = profile.work_types[work_type].options
    if answers.work_text:
        work_phrases = [answers.work_text]
    else:
        work_phrases = [p for p in (next((o.phrase for o in work_options if o.id == i), "") for i in answers.work_ids) if p]
    work = profile.work_clause(work_type, work_phrases)

    if answers.focus_text:
        moment = answers.focus_text
    else:
        moment = next((o.phrase for o in profile.focus[focus].options if o.id == answers.focus_id), "")

    measure = resolve_measure(persona, answers)
    assert measure is not None
    method = fill_manager(measure.method, manager)
    # Some families check goals in conversation with the manager (progress_with_manager); say so unless the method already does.
    rule = profile.progress_with_manager
    progress = rule.format(method=method, manager=manager) if rule and manager not in method else method

    ctx = Ctx(work=work, moment=moment, year=PLAN_YEAR, manager=manager, measure_line=fill_manager(measure.line, manager), progress=progress)

    templates = TEMPLATES[persona.role_family][focus]
    v = variant % len(templates)
    t = templates[v]
    description = t.description.format_map(vars(ctx))
    measure_text = t.measure.format_map(vars(ctx))
    category = CATEGORY_BY_FOCUS[focus]
    wanted = {*profile.initiatives[focus], *measure.extra_initiatives}
    initiatives = tuple(i for i in INITIATIVES if i in wanted)
    due_date = plan_end()

    prov = _DRAFT.provenance
    provenance = (
        prov.answers,
        prov.stage.format(stage=stage_name(persona.career_stage)),
        prov.guide if measure.id == "own" else prov.guide_with_measure.format(data_type=measure.data_type, collection=measure.collection),
    )

    return DraftProposal(
        description=description,
        measure=measure_text,
        category=category,
        initiatives=initiatives,
        start_date=plan_start(),
        due_date=due_date,
        status=_DRAFT.status,
        sizing_note=sizing_note(persona.career_stage, persona.role_family),
        smart=tuple(observe_goal(description, measure_text, due_date, category, list(initiatives))),
        provenance=provenance,
        variant=v,
        variant_count=len(templates),
    )
