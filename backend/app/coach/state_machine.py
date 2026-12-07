"""The goal coach's conversation: a pure, deterministic state machine.

`coach_step(session, event, make_id)` returns the next session. Invalid events return the
session itself (the same object), which the API reports as `changed: false`.

Nothing the coach drafts is applied anywhere: it only proposes. The UI applies a proposal when,
and only when, the person chooses "Use this draft".

What the coach says, and how long it pauses, is in agent_config.yaml (`goal_coach`, `pace`).
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Callable

from .agent_config import CONFIG
from .goal_drafts import FREE_TEXT_MAX, CoachAnswers, DraftProposal, compose_draft, normalize_free_text
from .personas import Persona
from .role_profiles import WORK_TYPES, fill_manager, focus_order, role_profile
from ..rolecontext.model import ExistingGoal, RoleContext

if TYPE_CHECKING:
    from .live.state import LiveState
    from .reflection import ReflectState

MakeId = Callable[[], str]

STEPS = tuple(CONFIG.goal_coach.steps)
MULTI_MAX = CONFIG.limits.multi_max
_MSG = CONFIG.goal_coach.messages
_PACE = CONFIG.pace


class COPY:
    @staticmethod
    def intro(first: str) -> str:
        return _MSG.intro.format(first=first)

    work_type = _MSG.work_type
    focus = _MSG.focus
    revise_focus = _MSG.revise_focus

    @staticmethod
    def measure(manager: str) -> str:
        return _MSG.measure.format(manager=manager)

    measure_placeholder = _MSG.measure_placeholder
    draft = _MSG.draft
    another_angle = _MSG.another_angle
    wrapped = _MSG.wrapped
    suggested_tag = _MSG.suggested_tag


@dataclass(frozen=True)
class CoachEvent:
    type: str  # start | choose | chooseMany | text | regenerate | revise | restart
    option_id: str | None = None
    option_ids: tuple[str, ...] = ()
    text: str | None = None


@dataclass(frozen=True)
class CoachMessage:
    id: str
    role: str  # "coach" | "user"
    text: str


@dataclass(frozen=True)
class PromptOption:
    id: str
    label: str
    description: str | None = None
    tag: str | None = None  # e.g. "Common for your role"


@dataclass(frozen=True)
class CoachPrompt:
    question: str
    kind: str  # "single" | "multi" | "cards"
    options: tuple[PromptOption, ...]
    allow_text: bool
    text_placeholder: str
    max: int | None = None  # for "multi": the most the person can pick
    text_max: int | None = None  # longest free-text answer accepted


@dataclass(frozen=True)
class CoachSession:
    persona: Persona
    step: str = "intro"
    answers: CoachAnswers = field(default_factory=CoachAnswers)
    variant: int = 0
    transcript: tuple[CoachMessage, ...] = ()
    prompt: CoachPrompt | None = None
    proposal: DraftProposal | None = None
    mode: str = "goal"  # "goal" (draft a goal) | "reflect" (talk through a goal you've come back to)
    reflection: ReflectState | None = None
    live: LiveState | None = None  # set only by the live coach (GOAL_COACH_MODE=live)
    # Captured once at session start (coach/role_context.py) and carried unchanged, also across a
    # restart: the role description matched to the person's SuccessFactors title (None when unmatched)
    # and their current-plan-year goals through the allow-list. Only the live coach sends them.
    role_context: RoleContext | None = None
    existing_goals: tuple[ExistingGoal, ...] = ()


def create_session(persona: Persona) -> CoachSession:
    return CoachSession(persona=persona)


def _coach(text: str, make_id: MakeId) -> CoachMessage:
    return CoachMessage(make_id(), "coach", text)


def _user(text: str, make_id: MakeId) -> CoachMessage:
    return CoachMessage(make_id(), "user", text)


def _work_type_prompt(p: Persona) -> CoachPrompt:
    prof = role_profile(p.role_family)
    return CoachPrompt(
        question=COPY.work_type,
        kind="single",
        options=tuple(PromptOption(t, prof.work_types[t].label, prof.work_types[t].description) for t in WORK_TYPES),
        allow_text=False,
        text_placeholder="",
    )


def _work_detail_prompt(p: Persona, type_: str) -> CoachPrompt:
    w = role_profile(p.role_family).work_types[type_]
    return CoachPrompt(
        question=w.question,
        kind=w.kind,
        options=tuple(PromptOption(o.id, o.label) for o in w.options),
        max=MULTI_MAX if w.kind == "multi" else None,
        allow_text=True,
        text_placeholder=w.text_placeholder,
        text_max=FREE_TEXT_MAX,
    )


def _focus_prompt(p: Persona, question: str) -> CoachPrompt:
    prof = role_profile(p.role_family)
    return CoachPrompt(
        question=question,
        kind="cards",
        options=tuple(
            PromptOption(f, prof.focus[f].label, prof.focus[f].description, COPY.suggested_tag if f == prof.suggested_focus else None)
            for f in focus_order(prof)
        ),
        allow_text=False,
        text_placeholder="",
    )


def _focus_detail_prompt(p: Persona, focus: str) -> CoachPrompt:
    f = role_profile(p.role_family).focus[focus]
    return CoachPrompt(
        question=f.question,
        kind="single",
        options=tuple(PromptOption(o.id, o.label) for o in f.options),
        allow_text=True,
        text_placeholder=f.text_placeholder,
        text_max=FREE_TEXT_MAX,
    )


def _measure_prompt(p: Persona) -> CoachPrompt:
    manager = p.manager.first_name
    return CoachPrompt(
        question=COPY.measure(manager),
        kind="single",
        options=tuple(PromptOption(m.id, fill_manager(m.label, manager)) for m in role_profile(p.role_family).measures),
        allow_text=True,
        text_placeholder=COPY.measure_placeholder,
        text_max=FREE_TEXT_MAX,
    )


def _ask(s: CoachSession, step: str, prompt: CoachPrompt, said: list[CoachMessage], answers: CoachAnswers, make_id: MakeId) -> CoachSession:
    """Move to a step that asks a question: the question becomes the coach's next message."""
    return replace(s, step=step, answers=answers, prompt=prompt, proposal=None, transcript=(*s.transcript, *said, _coach(prompt.question, make_id)))


def _draft_message(proposal: DraftProposal) -> str:
    return f"{COPY.draft} {proposal.sizing_note}" if proposal.sizing_note else COPY.draft


def _to_draft(s: CoachSession, answers: CoachAnswers, said: list[CoachMessage], make_id: MakeId) -> CoachSession:
    proposal = compose_draft(s.persona, answers, 0)
    return replace(
        s,
        step="draft",
        answers=answers,
        variant=0,
        prompt=None,
        proposal=proposal,
        transcript=(*s.transcript, *said, _coach(_draft_message(proposal), make_id)),
    )


def _start(s: CoachSession, make_id: MakeId) -> CoachSession:
    fresh = replace(create_session(s.persona), role_context=s.role_context, existing_goals=s.existing_goals)
    return _ask(fresh, "workType", _work_type_prompt(s.persona), [_coach(COPY.intro(s.persona.first_name), make_id)], fresh.answers, make_id)


def _option_label(prompt: CoachPrompt | None, option_id: str | None) -> str | None:
    if prompt is None or option_id is None:
        return None
    return next((o.label for o in prompt.options if o.id == option_id), None)


def _free_text(s: CoachSession, event: CoachEvent) -> str | None:
    """What the person said, as free text, or None when free text is not valid here."""
    if event.type != "text" or event.text is None or s.prompt is None or not s.prompt.allow_text:
        return None
    if len(event.text.strip()) > FREE_TEXT_MAX:
        return None  # longer than the composer allows: rejected, never cut
    t = normalize_free_text(event.text)
    return t or None


def coach_step(session: CoachSession, event: CoachEvent, make_id: MakeId) -> CoachSession:
    s = session
    persona = s.persona

    if event.type == "restart":
        return _start(s, make_id)
    if event.type == "start":
        return _start(s, make_id) if s.step == "intro" else s

    if event.type == "revise":
        if s.step in ("intro", "workType", "workDetail"):
            return s
        answers = s.answers.with_(focus=None, focus_id=None, focus_text=None, measure_id=None, measure_text=None)
        return replace(_ask(s, "focus", _focus_prompt(persona, COPY.revise_focus), [], answers, make_id), variant=0)

    if event.type == "regenerate":
        if s.step != "draft" or s.proposal is None:
            return s
        nxt = (s.variant + 1) % s.proposal.variant_count
        proposal = compose_draft(persona, s.answers, nxt)
        text = COPY.wrapped if nxt == 0 else COPY.another_angle
        return replace(s, variant=nxt, proposal=proposal, transcript=(*s.transcript, _coach(text, make_id)))

    text = _free_text(s, event)
    said_text = event.text.strip() if event.type == "text" and event.text is not None else ""

    if s.step in ("intro", "draft"):
        return s

    if s.step == "workType":
        if event.type != "choose":
            return s
        label = _option_label(s.prompt, event.option_id)
        if not label:
            return s
        type_ = event.option_id
        assert type_ is not None
        answers = s.answers.with_(work_type=type_, work_ids=(), work_text=None)
        return _ask(s, "workDetail", _work_detail_prompt(persona, type_), [_user(label, make_id)], answers, make_id)

    if s.step == "workDetail":
        if text:
            answers = s.answers.with_(work_ids=(), work_text=text)
            said = said_text
        elif event.type == "choose" and s.prompt is not None and s.prompt.kind == "single":
            label = _option_label(s.prompt, event.option_id)
            if not label:
                return s
            answers = s.answers.with_(work_ids=(event.option_id,), work_text=None)
            said = label
        elif event.type == "chooseMany" and s.prompt is not None and s.prompt.kind == "multi":
            ids = event.option_ids
            if len(ids) < 1 or len(ids) > MULTI_MAX or len(set(ids)) != len(ids):
                return s
            # Keep the order the options are offered in, so the draft reads naturally.
            ordered = [o for o in s.prompt.options if o.id in ids]
            if len(ordered) != len(ids):
                return s
            answers = s.answers.with_(work_ids=tuple(o.id for o in ordered), work_text=None)
            said = " · ".join(o.label for o in ordered)
        else:
            return s
        return _ask(s, "focus", _focus_prompt(persona, COPY.focus), [_user(said, make_id)], answers, make_id)

    if s.step == "focus":
        if event.type != "choose":
            return s
        label = _option_label(s.prompt, event.option_id)
        if not label:
            return s
        focus = event.option_id
        assert focus is not None
        answers = s.answers.with_(focus=focus, focus_id=None, focus_text=None)
        return _ask(s, "focusDetail", _focus_detail_prompt(persona, focus), [_user(label, make_id)], answers, make_id)

    if s.step in ("focusDetail", "measure"):
        id_key, text_key = ("focus_id", "focus_text") if s.step == "focusDetail" else ("measure_id", "measure_text")
        if text and event.type == "text":
            answers = s.answers.with_(**{id_key: None, text_key: text})
            said = said_text
        elif event.type == "choose":
            label = _option_label(s.prompt, event.option_id)
            if not label:
                return s
            answers = s.answers.with_(**{id_key: event.option_id, text_key: None})
            said = label
        else:
            return s
        if s.step == "focusDetail":
            return _ask(s, "measure", _measure_prompt(persona), [_user(said, make_id)], answers, make_id)
        return _to_draft(s, answers, [_user(said, make_id)], make_id)

    return s


def last_coach_message(s: CoachSession) -> CoachMessage | None:
    for m in reversed(s.transcript):
        if m.role == "coach":
            return m
    return None


def default_latency(nxt: CoachSession, prev: CoachSession) -> int:
    """How long the scripted coach "thinks" before a reply lands: longer for longer replies."""
    if nxt.step == "draft" and prev.step != "draft":
        return _PACE.first_draft_ms
    last = last_coach_message(nxt)
    words = len((last.text if last else "").split())
    return min(_PACE.max_ms, _PACE.base_ms + _PACE.per_word_ms * words)
