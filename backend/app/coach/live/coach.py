"""The live Claude coach: a second `GoalCoach` behind the same seam, used only with
GOAL_COACH_MODE=live. The model writes each turn's words; this module keeps every turn valid.

Each turn sends the input object (input.schema.json) as one user message of two content blocks:
the session's role context and goals in a stable <session_context> block (cached), then the rest
inside <turn_input> tags, with instructions.md as the system prompt and output.schema.json as structured output. The reply is
validated against the schema (exactly four options), checked for career steps, scores out of
five and the role's excluded words, and only then mapped onto the session the UI already renders:
a question with four options and a box to type, plus the draft card when there is a draft.

When a turn can't be used (refusal, invalid output, timeout, API error, a failed check), the
person still gets a whole turn: the scripted coach's reply for that step when the last turn was
scripted, otherwise the last live question again. The reason is logged as a category, never with
any text the person typed (G-12, G-28). The "Talk it through" reflection stays scripted.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace

import anthropic
from anthropic import AsyncAnthropicFoundry
from pydantic import ValidationError

from ... import telemetry
from ...llm import LlmSettings, load_settings, make_async_client
from ..agent_config import CONFIG
from ..goal_drafts import FREE_TEXT_MAX, CoachAnswers, DraftProposal, normalize_free_text
from ..goal_form import plan_end, plan_start
from ..reference import CATEGORY_VALUES, FIELD_LIMITS, INITIATIVES, PLAN_YEAR
from ..role_profiles import WORK_TYPES, fill_manager, role_profile
from ..scripted import CoachFactory, ScriptedCoach, scripted_coach_factory
from ..smart_observations import observe_goal
from ..stage_sizing import stage_name, stage_quote
from ..state_machine import MULTI_MAX, CoachEvent, CoachMessage, CoachPrompt, CoachSession, MakeId, PromptOption, _work_type_prompt, coach_step
from .files import API_OUTPUT_FORMAT, INSTRUCTIONS, OPTION_COUNT, SESSION_KEYS, LiveInput, LiveOutput
from .state import LiveState, create_live_session

log = logging.getLogger("goal_coach.live")

MAX_TOKENS = 8000  # room for adaptive thinking plus one reply; replies themselves are short
GENERATED_BY = "claude_live"
HANDOVER_AFTER = 2  # failed live turns in a row before the scripted coach takes over
# DR20: never name a career step. Any step token is flagged unless the next word is a benign noun
# ("P1 incidents", "the P1 SLA", "L3 on-call", "an L2 support role") or it continues a run of
# codes ("P1/P2 incidents"). Tokens are case-sensitive.
_STEP_TOKEN = r"(?:C|P|AP|L|SL)\d|EL"
_BENIGN_AFTER_STEP = r"incidents?|tickets?|support|priority|priorities|issues?|outages?|bugs?|tasks?|alerts?|escalations?|queues?|initiatives?|slas?|on-call"
STEP_PATTERN = re.compile(rf"\b(?:{_STEP_TOKEN})\b(?!/(?:{_STEP_TOKEN})\b|\s+(?i:{_BENIGN_AFTER_STEP})(?![\w-]))")
# CON19: a score out of five ("4 out of 5", "a 4/5", "rated 5/5"). Dates are removed first
# ("by 3/5", "due 3/5", "check in 2/5 and 4/5", "on 3/5/2027"), then any N/5 left is a score.
DATE_RUN = re.compile(r"\b(?:by|on|before|due|until|in)\s+[0-3]?\d/[01]?\d(?:\s*(?:,|and|or|&)\s*[0-3]?\d/[01]?\d)*", re.I)
OUT_OF_FIVE = re.compile(r"\b[0-5](?:\.\d)?\s*out\s+of\s*(?:5|five)\b|\b[0-5](?:\.\d)?\s*/\s*5\b(?!\s*/\s*\d)", re.I)


def scores_out_of_five(text: str) -> bool:
    return bool(OUT_OF_FIVE.search(DATE_RUN.sub(" ", text)))


# Options the person never needs to tap: they can always type their own answer.
TYPE_YOUR_OWN = re.compile(r"^(?:other|something else|type (?:your|my) own(?: answer)?|none of (?:these|the above))\W*$", re.I)


@dataclass(frozen=True)
class TurnOutcome:
    """One turn, as categories only: who answered, why it fell back, what kind of reply."""

    source: str  # "live" | "fallback"
    reason: str | None  # why it fell back
    kind: str | None
    scope_reason: str | None
    step: str


class LiveFailure(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _coach(text: str, make_id: MakeId) -> CoachMessage:
    return CoachMessage(make_id(), "coach", text)


def _user(text: str, make_id: MakeId) -> CoachMessage:
    return CoachMessage(make_id(), "user", text)


def intake(s: CoachSession, event: CoachEvent) -> tuple[str, str | None] | None:
    """What the person did, as (input event type, their words), or None when the event isn't valid
    here (the session comes back unchanged, as with the scripted coach)."""
    p = s.prompt
    if event.type == "restart":
        return "start", None
    if event.type == "start":
        return ("start", None) if s.step == "intro" else None
    if s.step == "intro":
        return None
    if event.type == "choose" and p is not None:
        label = next((o.label for o in p.options if o.id == event.option_id), None)
        return ("choice", label) if label else None
    if event.type == "chooseMany" and p is not None and p.kind == "multi":
        ids = event.option_ids
        picked = [o for o in p.options if o.id in ids]
        if not 1 <= len(ids) <= MULTI_MAX or len(set(ids)) != len(ids) or len(picked) != len(ids):
            return None
        return "choice", " · ".join(o.label for o in picked)
    if event.type == "text" and p is not None and p.allow_text and event.text is not None:
        if len(event.text.strip()) > FREE_TEXT_MAX or not normalize_free_text(event.text):
            return None  # longer than the composer allows: rejected, never cut
        return "text", event.text.strip()
    if event.type == "regenerate":
        return ("another_draft", None) if s.proposal is not None else None
    if event.type == "revise":
        return ("change_focus", None) if s.step not in ("intro", "workType", "workDetail") else None
    return None


# What the stable prefix block carries (captured once at session start). Job code, career step and
# department are never sent: they are for the role card only.
ROLE_CONTEXT_KEYS = ("job_title", "source_title", "source_version", "summary", "responsibilities", "skills")


def _json(obj: object) -> str:
    # "<" is escaped inside the JSON so text in it can't close the block it sits in.
    return json.dumps(obj, ensure_ascii=False).replace("<", "\\u003c")


def message_content(turn: dict) -> list[dict]:
    """The user message: block 1 is the session's role context and goals, byte-identical on every turn of a
    session (so it can be cached); block 2 is this turn's input."""
    session = {k: turn[k] for k in SESSION_KEYS}
    rest = {k: v for k, v in turn.items() if k not in SESSION_KEYS}
    return [
        {"type": "text", "text": f"<session_context>\n{_json(session)}\n</session_context>", "cache_control": {"type": "ephemeral"}},
        {"type": "text", "text": f"<turn_input>\n{_json(rest)}\n</turn_input>"},
    ]


def turn_input(s: CoachSession, kind: str, said: str | None) -> dict:
    """The object input.schema.json describes. The person's words go in `conversation` and
    `event.text` only, never into the instructions."""
    p = s.persona
    prof = role_profile(p.role_family)
    mgr = p.manager.first_name
    return {
        "role_context": None if s.role_context is None else {k: getattr(s.role_context, k) for k in ROLE_CONTEXT_KEYS},
        "existing_goals": [{"name": g.name, "description": g.description} for g in s.existing_goals],
        "person": {
            "first_name": p.first_name,
            "role_title": p.role_title,
            "role_family": p.role_family,
            "career_stage": stage_name(p.career_stage),
            "stage_quote": stage_quote(p.career_stage),
            "division": p.division,
            "team": p.team,
            "manager_first_name": mgr,
        },
        "plan_year": PLAN_YEAR,
        "current_step": s.step,
        "role_vocabulary": {
            "work_types": [{"label": prof.work_types[t].label, "description": prof.work_types[t].description} for t in WORK_TYPES],
            "focus_areas": [{"label": f.label, "description": f.description} for f in prof.focus.values()],
            "measures": [{"label": fill_manager(m.label, mgr), "description": m.data_type} for m in prof.measures],
        },
        "career_runway": {
            "categories": list(CATEGORY_VALUES),
            "initiatives": list(INITIATIVES),
            "description_max": FIELD_LIMITS["description"],
            "measure_max": FIELD_LIMITS["measure"],
        },
        "conversation": [{"role": m.role, "text": m.text} for m in s.transcript],
        "event": {"type": kind, "text": said},
    }


def tidy_options(options: list) -> list:
    """Drop repeats (ignoring case and spacing) and "other / something else / type your own" chips,
    then keep the first four. Fewer than four left fails validation and the turn falls back."""
    seen: set[str] = set()
    kept = []
    for o in options:
        label = o.get("label") if isinstance(o, dict) else None
        if not isinstance(label, str):
            kept.append(o)  # malformed: let validation reject it
            continue
        key = " ".join(label.split()).casefold()
        if key in seen or TYPE_YOUR_OWN.match(key):
            continue
        seen.add(key)
        kept.append(o)
    return kept[:OPTION_COUNT]


def check_output(out, s: CoachSession) -> None:
    """What the schema can't say. Raises LiveFailure with the reason category."""
    labels = [o.label.strip() for o in out.options]
    if not all(labels) or len({x.lower() for x in labels}) != len(labels) or not out.question.strip():
        raise LiveFailure("invalid_output")
    if (out.kind == "draft") != (out.draft is not None) or (out.kind == "draft" and out.step != "draft"):
        raise LiveFailure("invalid_output")
    if (out.kind == "out_of_scope") != (out.scope_reason is not None):
        raise LiveFailure("invalid_output")
    if out.kind in ("answer_then_question", "out_of_scope") and (out.step != s.step or not out.message.strip()):
        raise LiveFailure("invalid_output")  # an answer or a redirect says something, then stays on the step
    texts = [out.message, out.question, *labels]
    if out.draft is not None:
        texts += [out.draft.description, out.draft.measure]
    # One reason per rule, so the logs and llm:eval can count which rule fires.
    role_terms = role_profile(s.persona.role_family).excluded_patterns
    rules: list[tuple[str, Callable[[str], object]]] = [
        ("guard_step", STEP_PATTERN.search),
        ("guard_out_of_five", scores_out_of_five),
        ("guard_role_term", lambda t: any(p.search(t) for p in role_terms)),
    ]
    for name, hits in rules:
        if any(hits(t) for t in texts):
            raise LiveFailure(name)


def to_proposal(s: CoachSession, draft) -> DraftProposal:
    p = s.persona
    description, measure = draft.description.strip(), draft.measure.strip()
    initiatives = tuple(i for i in INITIATIVES if i in set(draft.initiatives))
    due = plan_end()
    prov = CONFIG.goal_coach.draft.provenance
    return DraftProposal(
        description=description,
        measure=measure,
        category=draft.category,
        initiatives=initiatives,
        start_date=plan_start(),
        due_date=due,
        status=CONFIG.goal_coach.draft.status,
        sizing_note=None,  # the scripted note is true of the templates only, not of a model's draft
        smart=tuple(observe_goal(description, measure, due, draft.category, list(initiatives))),
        provenance=(prov.answers, prov.stage.format(stage=stage_name(p.career_stage)), CONFIG.live_coach.provenance_ai),
        variant=0,
        variant_count=1,
        generated_by=GENERATED_BY,
    )


def apply_output(s: CoachSession, out, said: str | None, make_id: MakeId) -> CoachSession:
    said_msgs = [_user(said, make_id)] if said else []
    lines = [_coach(out.message.strip(), make_id)] if out.message.strip() else []
    question = out.question.strip()
    prompt = CoachPrompt(
        question=question,
        kind="single",
        options=tuple(PromptOption(f"o{i + 1}", o.label.strip()) for i, o in enumerate(out.options)),
        allow_text=True,
        text_placeholder=CONFIG.live_coach.text_placeholder,
        text_max=FREE_TEXT_MAX,
    )
    if out.draft is not None:
        proposal = to_proposal(s, out.draft)
    else:  # an answer or a redirect at the draft step keeps the draft on screen
        proposal = s.proposal if out.step == "draft" else None
    return replace(
        s,
        step=out.step,
        prompt=prompt,
        proposal=proposal,
        variant=0,
        transcript=(*s.transcript, *said_msgs, *lines, _coach(question, make_id)),
        live=LiveState("live"),
    )


class LiveCoach:
    def __init__(
        self,
        client: AsyncAnthropicFoundry,
        settings: LlmSettings,
        scripted: ScriptedCoach,
        report: Callable[[TurnOutcome], None] | None = None,
        allowed: Callable[[], bool] | None = None,
    ) -> None:
        self.client = client
        # The kill switch's second gate, asked before every model call: False (the coach is off, or turned down to
        # scripted) means no call is made and the turn falls back to the scripted reply. None only in unit tests.
        self.allowed = allowed
        self.settings = settings
        self.scripted = scripted
        self.report = report
        self.last_outcome: TurnOutcome | None = None  # read by the route for telemetry (categories only)

    async def respond(self, session: CoachSession, event: CoachEvent, make_id: MakeId) -> CoachSession:
        if session.mode != "goal":
            return await self.scripted.respond(session, event, make_id)  # the reflection stays scripted
        if session.live is not None and session.live.scripted_only and event.type != "restart":
            # Handed over after repeated failures: scripted for the rest of the interview ("Start over" tries the model again).
            return self._scripted_only(session, event, make_id)
        taken = intake(session, event)
        if taken is None:
            return session
        kind, said = taken
        base = replace(create_live_session(session.persona), role_context=session.role_context, existing_goals=session.existing_goals) if event.type == "restart" else session
        try:
            out = await self._ask(base, kind, said)
        except LiveFailure as e:
            nxt = self._fallback(base, session, event, said, make_id)
            log.warning("live coach fell back: reason=%s step=%s", e.reason, base.step)
            self._report(TurnOutcome("fallback", e.reason, None, None, nxt.step))
            return nxt
        log.info("live coach turn: kind=%s scope=%s step=%s", out.kind, out.scope_reason, out.step)
        self._report(TurnOutcome("live", None, out.kind, out.scope_reason, out.step))
        return apply_output(base, out, said, make_id)

    def _report(self, outcome: TurnOutcome) -> None:
        self.last_outcome = outcome
        if self.report is not None:
            self.report(outcome)

    async def _ask(self, s: CoachSession, kind: str, said: str | None):
        if self.allowed is not None and not self.allowed():
            raise LiveFailure("kill_switch")  # before any span or request: nothing reaches the model
        turn = turn_input(s, kind, said)
        try:
            LiveInput.model_validate(turn)
        except ValidationError:
            raise LiveFailure("input_invalid") from None
        content = message_content(turn)
        # One gen_ai.chat span per model call: model, tokens, finish reason, effort, error class.
        # Never the prompt or the completion (G-12; app/telemetry/allowlist.yaml).
        call = {"app.session_id": telemetry.current_session_id(), "gen_ai.operation.name": "chat", "gen_ai.provider.name": "anthropic", "gen_ai.request.model": self.settings.deployment, "app.effort": self.settings.effort}
        with telemetry.span("gen_ai.chat", call, audit="model_call", audit_on_error=True) as chat:
            try:
                response = await self.client.messages.create(
                    model=self.settings.deployment,
                    max_tokens=MAX_TOKENS,
                    thinking={"type": "adaptive"},
                    output_config={"effort": self.settings.effort, "format": API_OUTPUT_FORMAT},
                    system=INSTRUCTIONS,
                    messages=[{"role": "user", "content": content}],
                )
            except anthropic.APITimeoutError as e:
                chat.fail(e)
                raise LiveFailure("timeout") from None
            except anthropic.RateLimitError as e:
                chat.fail(e)
                raise LiveFailure("rate_limited") from None
            except anthropic.APIStatusError as e:
                chat.fail(e)
                raise LiveFailure(f"api_error_{e.status_code}") from None
            except anthropic.APIConnectionError as e:
                chat.fail(e)
                raise LiveFailure("connection") from None
            usage = response.usage
            chat.update(
                {
                    "gen_ai.response.model": response.model,
                    "gen_ai.usage.input_tokens": usage.input_tokens,
                    "gen_ai.usage.output_tokens": usage.output_tokens,
                    "gen_ai.usage.cache_read.input_tokens": usage.cache_read_input_tokens,
                    "gen_ai.usage.cache_creation.input_tokens": usage.cache_creation_input_tokens,
                    "gen_ai.response.finish_reasons": [response.stop_reason] if response.stop_reason else None,
                }
            )
        if response.stop_reason == "refusal":
            category = response.stop_details.category if response.stop_details else None
            raise LiveFailure(f"refusal_{category}" if category else "refusal")
        if response.stop_reason != "end_turn":
            raise LiveFailure(f"stop_{response.stop_reason}")
        text = "".join(b.text for b in response.content if b.type == "text")
        try:
            data = json.loads(text)
            if isinstance(data, dict) and isinstance(data.get("options"), list):
                data["options"] = tidy_options(data["options"])
            out = LiveOutput.model_validate(data)
        except (ValueError, ValidationError):
            raise LiveFailure("invalid_output") from None  # fewer than four options lands here too
        check_output(out, s)
        return out

    def _fallback(self, base: CoachSession, session: CoachSession, event: CoachEvent, said: str | None, make_id: MakeId) -> CoachSession:
        live_last = base.live is not None and base.live.last_turn == "live"
        failures = (base.live.failures if base.live else 0) + 1
        if not live_last:
            # The last turn was scripted (or there was none): the scripted coach can take this step.
            # Failures count here too, so a model that is down from the start stops being called.
            scripted_event = CoachEvent("start") if event.type == "restart" else event
            nxt = coach_step(base, scripted_event, make_id)
            if nxt is not base:
                handed_over = failures >= HANDOVER_AFTER
                if handed_over:  # the same note as any handover, before the next question
                    note = _coach(CONFIG.live_coach.handover, make_id)
                    t = nxt.transcript
                    nxt = replace(nxt, transcript=(*t[:-1], note, t[-1]) if nxt.prompt is not None else (*t, note))
                return replace(nxt, live=LiveState("scripted", failures, scripted_only=handed_over))
        said_msgs = [_user(said, make_id)] if said else []
        if failures >= HANDOVER_AFTER and base.step == "draft" and base.proposal is not None:
            # At a live draft: keep the draft on screen; the scripted questions start only if asked for.
            note = _coach(CONFIG.live_coach.handover_draft, make_id)
            return replace(
                base,
                answers=CoachAnswers(),
                prompt=None,
                variant=0,
                transcript=(*base.transcript, *said_msgs, note),
                live=LiveState("scripted", failures, scripted_only=True),
            )
        if failures >= HANDOVER_AFTER:
            # The model keeps failing: hand the rest of the interview to the scripted coach. Live
            # answers are free text and don't map onto the scripted chips, so it starts at its
            # first question rather than guess.
            prompt = _work_type_prompt(base.persona)
            notes = (_coach(CONFIG.live_coach.handover, make_id), _coach(CONFIG.live_coach.scripted_restart, make_id))
            return replace(
                base,
                step="workType",
                answers=CoachAnswers(),
                prompt=prompt,
                proposal=None,
                variant=0,
                transcript=(*base.transcript, *said_msgs, *notes, _coach(prompt.question, make_id)),
                live=LiveState("scripted", failures, scripted_only=True),
            )
        if base.prompt is not None:
            # The last question came from the model: ask it again, unchanged.
            return replace(
                base,
                transcript=(*base.transcript, *said_msgs, _coach(CONFIG.live_coach.reask, make_id), _coach(base.prompt.question, make_id)),
                live=replace(base.live or LiveState(), failures=failures),
            )
        return session

    def _scripted_only(self, session: CoachSession, event: CoachEvent, make_id: MakeId) -> CoachSession:
        kept_live_draft = session.step == "draft" and session.answers.work_type is None
        if kept_live_draft and event.type == "regenerate":
            # The live draft kept at handover stays: no model call, no restart, one short note.
            return replace(session, transcript=(*session.transcript, _coach(CONFIG.live_coach.no_new_draft, make_id)))
        if kept_live_draft and event.type == "revise":
            # "Change my answers": the scripted coach has no answers to start from, so it asks from
            # its first question.
            prompt = _work_type_prompt(session.persona)
            lines = (_coach(CONFIG.live_coach.scripted_restart, make_id), _coach(prompt.question, make_id))
            return replace(session, step="workType", prompt=prompt, proposal=None, variant=0, transcript=(*session.transcript, *lines))
        nxt = coach_step(session, event, make_id)
        return nxt if nxt is session else replace(nxt, live=session.live)


def live_coach_factory(
    delay_enabled: bool, env: Mapping[str, str], report: Callable[[TurnOutcome], None] | None = None, allowed: Callable[[], bool] | None = None
) -> CoachFactory:
    """Built once at startup in live mode. Missing Foundry settings stop startup, naming the variable. `allowed` is the
    kill switch's gate (web.py), asked before every model call."""
    settings = load_settings(env)
    # No SDK retries: a retried timeout would double GOAL_COACH_LLM_TIMEOUT_S. A failed turn falls back instead.
    client = make_async_client(env, timeout=settings.timeout_s, max_retries=0)
    scripted = scripted_coach_factory(delay_enabled)

    def make(pace: str) -> LiveCoach:
        return LiveCoach(client, settings, scripted(pace), report, allowed)

    make.close = client.close  # type: ignore[attr-defined]  # web.py closes the client on shutdown
    return make
