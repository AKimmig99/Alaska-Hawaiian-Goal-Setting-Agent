"""The "Talk it through" reflection: a short scripted conversation about a goal the person has
come back to across periods. A pure, deterministic state machine beside the goal coach's, behind
the same GoalCoach seam (ScriptedCoach dispatches on `session.mode`).

It asks how the goal has gone, then offers a next step or keeping it as it is. It is support,
not assessment: no scores, no "failed", nothing shown to a manager, nothing stored. There is no
free text: quick replies only. Invalid events return the session itself (the same object).

What it says and offers is in agent_config.yaml (`reflection`).
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from .agent_config import CONFIG, KEEP
from .goal_drafts import DraftProposal
from .goal_form import plan_end, plan_start
from .personas import Persona
from .reference import PLAN_YEAR
from .reflection_drafts import ANGLES, NEXT_STEPS, Fill, goal_phrase
from .smart_observations import observe_goal
from .stage_sizing import sizing_note, stage_name
from .state_machine import CoachEvent, CoachMessage, CoachPrompt, CoachSession, MakeId, PromptOption

STEPS = tuple(CONFIG.reflection.steps)
_R = CONFIG.reflection
_MSG = _R.messages


@dataclass(frozen=True)
class ReflectContext:
    thread_id: str
    plan_years: tuple[int, ...]
    topic: str | None
    newest_text: str
    current_ref: str | None  # set when the thread reaches a goal submitted for this period
    category: str | None
    initiatives: tuple[str, ...]


@dataclass(frozen=True)
class ReflectState:
    context: ReflectContext
    progress: str | None = None
    follow: str | None = None
    angle: str | None = None  # the angle the person chose (the draft cycles from it)


def periods_phrase(years: tuple[int, ...]) -> str:
    words = [str(y) for y in years]
    return words[0] if len(words) == 1 else ", ".join(words[:-1]) + " and " + words[-1]


class COPY:
    @staticmethod
    def intro(first: str, ctx: ReflectContext) -> str:
        starts = _MSG.intro_starts.format(topic=ctx.topic) if ctx.topic else ""
        return _MSG.intro.format(first=first, periods=periods_phrase(ctx.plan_years), starts=starts)

    progress = _MSG.progress
    next_step = _MSG.next_step
    revise = _MSG.revise
    draft = _MSG.draft
    another = _MSG.another
    wrapped = _MSG.wrapped
    keep = _MSG.keep
    fits = _MSG.fits

    @staticmethod
    def revision_note(year: int) -> str:
        return _MSG.revision_note.format(year=year)


PROGRESS = tuple((x.id, x.label, x.ack) for x in _R.progress)


@dataclass(frozen=True)
class Follow:
    id: str
    label: str
    angle: str  # recommended next step
    support: str | None = None  # a sentence for the draft's measure; None uses the default


@dataclass(frozen=True)
class FollowUp:
    question: str
    options: tuple[Follow, ...]


DEFAULT_SUPPORT = _R.default_support

FOLLOW_UPS: dict[str, dict[str, FollowUp]] = {
    family: {
        progress: FollowUp(fu.question, tuple(Follow(o.id, o.label, o.angle, o.support) for o in fu.options))
        for progress, fu in by_progress.items()
    }
    for family, by_progress in _R.follow_ups.items()
}

NEXT_OPTIONS = {family: tuple((o.id, o.label, o.description) for o in opts) for family, opts in _R.next_options.items()}


def _fill(text: str, p: Persona) -> str:
    return text.replace("{mgr}", p.manager.first_name).replace("{year}", str(PLAN_YEAR))


def create_reflection(persona: Persona, ctx: ReflectContext) -> CoachSession:
    return CoachSession(persona=persona, mode="reflect", reflection=ReflectState(ctx))


def _state(s: CoachSession) -> ReflectState:
    assert s.reflection is not None
    return s.reflection


def _coach(text: str, make_id: MakeId) -> CoachMessage:
    return CoachMessage(make_id(), "coach", text)


def _user(text: str, make_id: MakeId) -> CoachMessage:
    return CoachMessage(make_id(), "user", text)


def _progress_prompt() -> CoachPrompt:
    return CoachPrompt(COPY.progress, "single", tuple(PromptOption(i, label) for i, label, _ in PROGRESS), False, "")


def _follow_up(p: Persona, progress: str) -> FollowUp:
    return FOLLOW_UPS[p.role_family][progress]


def _follow_prompt(p: Persona, progress: str) -> CoachPrompt:
    fu = _follow_up(p, progress)
    return CoachPrompt(_fill(fu.question, p), "single", tuple(PromptOption(o.id, _fill(o.label, p)) for o in fu.options), False, "")


def _recommended(p: Persona, st: ReflectState) -> str | None:
    if st.progress is None or st.follow is None:
        return None
    return next((o.angle for o in _follow_up(p, st.progress).options if o.id == st.follow), None)


def _next_prompt(p: Persona, st: ReflectState, question: str) -> CoachPrompt:
    rec = _recommended(p, st)
    return CoachPrompt(
        question,
        "cards",
        tuple(PromptOption(i, label, _fill(desc, p), COPY.fits if i == rec else None) for i, label, desc in NEXT_OPTIONS[p.role_family]),
        False,
        "",
    )


def _ask(s: CoachSession, step: str, prompt: CoachPrompt, said: list[CoachMessage], st: ReflectState, make_id: MakeId) -> CoachSession:
    return replace(
        s, step=step, reflection=st, prompt=prompt, proposal=None, variant=0, transcript=(*s.transcript, *said, _coach(prompt.question, make_id))
    )


def _support(p: Persona, st: ReflectState) -> str:
    follow = None
    if st.progress and st.follow:
        follow = next((o for o in _follow_up(p, st.progress).options if o.id == st.follow), None)
    return _fill(follow.support if follow and follow.support else DEFAULT_SUPPORT, p)


def compose_next_step(p: Persona, st: ReflectState, angle: str, variant: int) -> DraftProposal:
    ctx = st.context
    fill = Fill(goal=goal_phrase(ctx.topic), manager=p.manager.first_name, year=PLAN_YEAR, support=_support(p, st))
    template = NEXT_STEPS[p.role_family][angle]
    description, measure = template.description.format_map(vars(fill)), template.measure.format_map(vars(fill))
    category = ctx.category or _R.default_category
    initiatives = ctx.initiatives
    due = plan_end()
    years = ctx.plan_years
    return DraftProposal(
        description=description,
        measure=measure,
        category=category,
        initiatives=initiatives,
        start_date=plan_start(),
        due_date=due,
        status="Not Started",
        sizing_note=sizing_note(p.career_stage, p.role_family),
        smart=tuple(observe_goal(description, measure, due, category, list(initiatives))),
        provenance=(
            _R.provenance.answers,
            _R.provenance.history.format(first=years[0], last=years[-1]),
            _R.provenance.stage.format(stage=stage_name(p.career_stage)),
        ),
        variant=variant,
        variant_count=len(ANGLES),
    )


def _draft_message(p: Persona, st: ReflectState, proposal: DraftProposal) -> str:
    parts = [COPY.draft]
    if proposal.sizing_note:
        parts.append(proposal.sizing_note)
    if st.context.current_ref:
        parts.append(COPY.revision_note(PLAN_YEAR))
    return " ".join(parts)


def _angle_for(st: ReflectState, variant: int) -> str:
    assert st.angle is not None
    return ANGLES[(ANGLES.index(st.angle) + variant) % len(ANGLES)]


def _start(s: CoachSession, make_id: MakeId) -> CoachSession:
    st = ReflectState(_state(s).context)
    fresh = replace(s, step="intro", reflection=st, prompt=None, proposal=None, variant=0, transcript=s.transcript)
    return _ask(fresh, "reflectProgress", _progress_prompt(), [_coach(COPY.intro(s.persona.first_name, st.context), make_id)], st, make_id)


def _label(prompt: CoachPrompt | None, option_id: str | None) -> str | None:
    if prompt is None or option_id is None:
        return None
    return next((o.label for o in prompt.options if o.id == option_id), None)


def reflect_step(session: CoachSession, event: CoachEvent, make_id: MakeId) -> CoachSession:
    s = session
    p = s.persona
    if s.mode != "reflect" or s.reflection is None:
        return s
    st = s.reflection

    if event.type == "restart":
        return _start(s, make_id)
    if event.type == "start":
        return _start(s, make_id) if s.step == "intro" else s

    if event.type == "revise":
        if s.step not in ("draft", "reflectDone"):
            return s
        st2 = replace(st, angle=None)
        return _ask(s, "reflectNext", _next_prompt(p, st2, COPY.revise), [], st2, make_id)

    if event.type == "regenerate":
        if s.step != "draft" or s.proposal is None or st.angle is None:
            return s
        nxt = (s.variant + 1) % len(ANGLES)
        proposal = compose_next_step(p, st, _angle_for(st, nxt), nxt)
        text = COPY.wrapped if nxt == 0 else COPY.another
        return replace(s, variant=nxt, proposal=proposal, transcript=(*s.transcript, _coach(text, make_id)))

    if event.type != "choose":
        return s  # no free text or multi-select in the reflection
    label = _label(s.prompt, event.option_id)
    if not label:
        return s
    choice = event.option_id
    assert choice is not None

    if s.step == "reflectProgress":
        ack = next(a for i, _, a in PROGRESS if i == choice)
        st2 = replace(st, progress=choice, follow=None, angle=None)
        follow = _follow_prompt(p, choice)
        return _ask(s, "reflectFollowUp", follow, [_user(label, make_id), _coach(ack, make_id)], st2, make_id)

    if s.step == "reflectFollowUp":
        st2 = replace(st, follow=choice, angle=None)
        return _ask(s, "reflectNext", _next_prompt(p, st2, COPY.next_step), [_user(label, make_id)], st2, make_id)

    if s.step == "reflectNext":
        if choice == KEEP:
            st2 = replace(st, angle=None)
            return replace(
                s,
                step="reflectDone",
                reflection=st2,
                prompt=None,
                proposal=None,
                variant=0,
                transcript=(*s.transcript, _user(label, make_id), _coach(COPY.keep, make_id)),
            )
        st2 = replace(st, angle=choice)
        proposal = compose_next_step(p, st2, choice, 0)
        return replace(
            s,
            step="draft",
            reflection=st2,
            prompt=None,
            proposal=proposal,
            variant=0,
            transcript=(*s.transcript, _user(label, make_id), _coach(_draft_message(p, st2, proposal), make_id)),
        )

    return s
