"""Loads and checks agent_config.yaml: the coach's words, templates and API shapes.

Read once, at import (that is, at startup). Anything missing, misspelled, of the wrong type, or
using a placeholder its text can't take stops startup with a message naming the key. The coach
modules read `CONFIG` and nothing else; app/api/schemas.py builds its request models from `io`.
"""

from __future__ import annotations

import re
import string
from pathlib import Path
from typing import Annotated, Any, Literal

import yaml
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, ValidationError, model_validator

CONFIG_PATH = Path(__file__).with_name("agent_config.yaml")

# What the state machines handle. These names are code, not copy: the file must list exactly these.
GOAL_STEPS = ["intro", "workType", "workDetail", "focus", "focusDetail", "measure", "draft"]
REFLECT_STEPS = ["intro", "reflectProgress", "reflectFollowUp", "reflectNext", "reflectDone", "draft"]
EVENTS = {"start", "choose", "chooseMany", "text", "regenerate", "revise", "restart"}
KEEP = "keep"  # the reflection option that ends without a draft


class AgentConfigError(RuntimeError):
    pass


def _text(*names: str):
    """A string whose {placeholders} must all be in `names`."""
    allowed = set(names)

    def check(value: str) -> str:
        try:
            fields = [(f, conv, spec) for _, f, spec, conv in string.Formatter().parse(value) if f is not None]
        except ValueError as e:
            raise ValueError(f"unbalanced braces ({e})") from None
        for f, conv, spec in fields:
            if f not in allowed or conv or spec:
                can = ", ".join("{" + n + "}" for n in names) if names else "no placeholders"
                raise ValueError(f"unknown placeholder {{{f}}}; this text can use {can}")
        return value

    return Annotated[str, AfterValidator(check)]


Plain = _text()


class _M(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


# -- limits and pace ---------------------------------------------------------------------------


class Limits(_M):
    free_text_max: int = Field(gt=0)
    multi_max: int = Field(gt=0)


class Pace(_M):
    first_draft_ms: int = Field(ge=0)
    base_ms: int = Field(ge=0)
    per_word_ms: int = Field(ge=0)
    max_ms: int = Field(ge=0)
    reduced_motion_ms: int = Field(ge=0)


# -- goal coach --------------------------------------------------------------------------------


class GoalMessages(_M):
    intro: _text("first")
    work_type: Plain
    focus: Plain
    revise_focus: Plain
    measure: _text("manager")
    measure_placeholder: Plain
    draft: Plain
    another_angle: Plain
    wrapped: Plain
    suggested_tag: Plain


class DraftProvenance(_M):
    answers: Plain
    stage: _text("stage")
    guide: Plain
    guide_with_measure: _text("data_type", "collection")


class OwnMeasure(_M):
    line: _text("text")
    method: _text("manager")
    data_type: Plain
    collection: Plain


class DraftRules(_M):
    status: Plain
    category_by_focus: dict[str, Plain]
    provenance: DraftProvenance
    own_measure: OwnMeasure


class GoalCoachConfig(_M):
    steps: list[str]
    work_types: list[str] = Field(min_length=1)
    focus_areas: list[str] = Field(min_length=1)
    messages: GoalMessages
    draft: DraftRules

    @model_validator(mode="after")
    def _steps(self):
        if self.steps != GOAL_STEPS:
            raise ValueError(f"steps must be exactly {GOAL_STEPS} (the state machine's steps)")
        return self


# -- stages ------------------------------------------------------------------------------------


class Quote(_M):
    list: Literal["keyElements", "keyQuestions"]
    index: int = Field(ge=0)


class Stage(_M):
    name: Plain
    quote: Quote | None
    sizing_why: dict[str, Plain] | None


class StageText(_M):
    label: _text("stage")
    sizing_note_describes: _text("stage", "quote", "why")
    sizing_note_asks: _text("stage", "quote", "why")


# -- SMART -------------------------------------------------------------------------------------


class SmartNote(_M):
    present: Plain
    offer: _text("prompt")


class Smart(_M):
    closing: Plain
    notes: dict[Literal["S", "M", "A", "R", "T"], SmartNote]

    @model_validator(mode="after")
    def _all_five(self):
        missing = [k for k in "SMART" if k not in self.notes]
        if missing:
            raise ValueError(f"notes needs an entry for {', '.join(missing)}")
        return self


# -- role profiles and goal templates ----------------------------------------------------------

Mgr = _text("manager")


class Choice(_M):
    id: str = Field(min_length=1, max_length=64)
    label: Mgr
    phrase: Plain


class WorkType(_M):
    label: Plain
    description: Plain
    question: Plain
    kind: Literal["single", "multi"]
    text_placeholder: Plain
    options: list[Choice] = Field(min_length=1)


class Focus(_M):
    label: Plain
    description: Plain
    question: Plain
    text_placeholder: Plain
    options: list[Choice] = Field(min_length=1)


class Measure(_M):
    id: str = Field(min_length=1, max_length=64)
    label: Mgr
    line: Mgr
    method: Mgr
    data_type: Plain
    collection: Plain
    extra_initiatives: list[Plain] = []


class ExcludedPattern(_M):
    pattern: str
    ignore_case: bool = False


class RoleProfile(_M):
    suggested_focus: str
    progress_with_manager: _text("method", "manager") | None
    work_clause: dict[str, _text("work") | dict[int, _text("work")]]
    work_types: dict[str, WorkType]
    focus: dict[str, Focus]
    measures: list[Measure] = Field(min_length=1)
    initiatives: dict[str, list[Plain]]
    excluded_patterns: list[ExcludedPattern]


class Template(_M):
    description: _text("work", "moment", "year", "manager", "measure_line", "progress")
    measure: _text("work", "moment", "year", "manager", "measure_line", "progress")


# -- reflection --------------------------------------------------------------------------------

MgrYear = _text("mgr", "year")


class ReflectMessages(_M):
    intro: _text("first", "periods", "starts")
    intro_starts: _text("topic")
    progress: Plain
    next_step: Plain
    revise: Plain
    draft: Plain
    another: Plain
    wrapped: Plain
    keep: Plain
    fits: Plain
    revision_note: _text("year")


class GoalPhrase(_M):
    no_topic: Plain
    topic: _text("topic")


class ReflectProvenance(_M):
    answers: Plain
    history: _text("first", "last")
    stage: _text("stage")


class Progress(_M):
    id: str = Field(min_length=1, max_length=64)
    label: Plain
    ack: Plain


class Follow(_M):
    id: str = Field(min_length=1, max_length=64)
    label: MgrYear
    angle: str
    support: MgrYear | None = None


class FollowUp(_M):
    question: MgrYear
    options: list[Follow] = Field(min_length=1)


class NextOption(_M):
    id: str
    label: Plain
    description: MgrYear


class NextStep(_M):
    description: _text("goal", "manager", "year", "support")
    measure: _text("goal", "manager", "year", "support")


class ReflectionConfig(_M):
    steps: list[str]
    messages: ReflectMessages
    angles: list[str] = Field(min_length=1)
    default_support: MgrYear
    default_category: Plain
    goal_phrase: GoalPhrase
    provenance: ReflectProvenance
    progress: list[Progress] = Field(min_length=1)
    follow_ups: dict[str, dict[str, FollowUp]]
    next_options: dict[str, list[NextOption]]
    next_steps: dict[str, dict[str, NextStep]]

    @model_validator(mode="after")
    def _steps(self):
        if self.steps != REFLECT_STEPS:
            raise ValueError(f"steps must be exactly {REFLECT_STEPS} (the state machine's steps)")
        if KEEP in self.angles:
            raise ValueError(f"angles can't include '{KEEP}': it is the option that ends without a draft")
        return self


# -- live coach --------------------------------------------------------------------------------


class LiveCoachCopy(_M):
    reask: Plain
    handover: Plain
    handover_draft: Plain
    no_new_draft: Plain
    scripted_restart: Plain
    text_placeholder: Plain
    provenance_ai: Plain


# -- io ----------------------------------------------------------------------------------------

FieldSpec = str | dict[str, Any]  # checked when the models are built (schemas.py, io_models.py)


class IoConfig(_M):
    requests: dict[str, dict[str, FieldSpec]]
    events: dict[str, dict[str, FieldSpec]]
    responses: dict[str, dict[str, FieldSpec]]

    @model_validator(mode="after")
    def _events(self):
        if set(self.events) != EVENTS:
            raise ValueError(f"events must be exactly {sorted(EVENTS)} (the commands the state machines handle)")
        return self


# -- the file ----------------------------------------------------------------------------------


class AgentConfig(_M):
    version: Literal[1]
    limits: Limits
    pace: Pace
    goal_coach: GoalCoachConfig
    stages: dict[str, Stage]
    stage_text: StageText
    smart: Smart
    role_profiles: dict[str, RoleProfile] = Field(min_length=1)
    goal_templates: dict[str, dict[str, list[Template]]]
    reflection: ReflectionConfig
    live_coach: LiveCoachCopy
    io: IoConfig

    @model_validator(mode="after")
    def _cross_checks(self):
        """Everything that must line up across sections, so a gap fails here, not mid-conversation."""
        problems: list[str] = []
        families = set(self.role_profiles)
        gc, rf = self.goal_coach, self.reflection

        def same_keys(where: str, got, want) -> None:
            got, want = set(got), set(want)
            if got != want:
                parts = [f"missing {sorted(want - got)}" if want - got else "", f"unexpected {sorted(got - want)}" if got - want else ""]
                problems.append(f"{where}: {', '.join(p for p in parts if p)}")

        same_keys("goal_coach.draft.category_by_focus", gc.draft.category_by_focus, gc.focus_areas)
        for fam, p in self.role_profiles.items():
            at = f"role_profiles.{fam}"
            same_keys(f"{at}.work_types", p.work_types, gc.work_types)
            same_keys(f"{at}.focus", p.focus, gc.focus_areas)
            same_keys(f"{at}.initiatives", p.initiatives, gc.focus_areas)
            if p.suggested_focus not in gc.focus_areas:
                problems.append(f"{at}.suggested_focus: '{p.suggested_focus}' is not one of goal_coach.focus_areas")
            for t in p.work_clause:
                if t not in gc.work_types:
                    problems.append(f"{at}.work_clause.{t}: not one of goal_coach.work_types")
            for kind, items in [("work_types", p.work_types), ("focus", p.focus)]:
                for k, v in items.items():
                    ids = [o.id for o in v.options]
                    if len(set(ids)) != len(ids):
                        problems.append(f"{at}.{kind}.{k}.options: option ids must be unique")
            ids = [m.id for m in p.measures]
            if len(set(ids)) != len(ids) or "own" in ids:
                problems.append(f"{at}.measures: ids must be unique and not 'own' (the person's own measure)")
            for i, x in enumerate(p.excluded_patterns):
                try:
                    re.compile(x.pattern)
                except re.error as e:
                    problems.append(f"{at}.excluded_patterns[{i}]: not a regular expression ({e})")

        same_keys("goal_templates", self.goal_templates, families)
        for fam, by_focus in self.goal_templates.items():
            same_keys(f"goal_templates.{fam}", by_focus, gc.focus_areas)
            for focus, ts in by_focus.items():
                if not ts:
                    problems.append(f"goal_templates.{fam}.{focus}: needs at least one template")

        for sid, st in self.stages.items():
            if st.sizing_why is not None:
                same_keys(f"stages.{sid}.sizing_why", st.sizing_why, families)

        progress_ids = [x.id for x in rf.progress]
        same_keys("reflection.follow_ups", rf.follow_ups, families)
        same_keys("reflection.next_options", rf.next_options, families)
        same_keys("reflection.next_steps", rf.next_steps, families)
        for fam in families & set(rf.follow_ups):
            same_keys(f"reflection.follow_ups.{fam}", rf.follow_ups[fam], progress_ids)
            for prog, fu in rf.follow_ups[fam].items():
                for o in fu.options:
                    if o.angle not in [*rf.angles, KEEP]:
                        problems.append(f"reflection.follow_ups.{fam}.{prog}.{o.id}.angle: '{o.angle}' is not one of reflection.angles or '{KEEP}'")
        for fam in families & set(rf.next_options):
            got = [o.id for o in rf.next_options[fam]]
            if sorted(got) != sorted([*rf.angles, KEEP]):
                problems.append(f"reflection.next_options.{fam}: must offer each angle once plus '{KEEP}', got {got}")
        for fam in families & set(rf.next_steps):
            same_keys(f"reflection.next_steps.{fam}", rf.next_steps[fam], rf.angles)

        if problems:
            raise ValueError("; ".join(problems))
        return self


class _UniqueKeyLoader(yaml.SafeLoader):
    """Refuses a key that appears twice in one mapping (plain PyYAML keeps the last silently)."""


def _mapping(loader: _UniqueKeyLoader, node: yaml.MappingNode, deep: bool = False) -> dict:
    loader.flatten_mapping(node)
    out: dict = {}
    for k_node, v_node in node.value:
        key = loader.construct_object(k_node, deep=deep)
        if key in out:
            raise yaml.constructor.ConstructorError(None, None, f"duplicate key {key!r}", k_node.start_mark)
        out[key] = loader.construct_object(v_node, deep=deep)
    return out


_UniqueKeyLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _mapping)


def load(path: Path = CONFIG_PATH) -> AgentConfig:
    try:
        raw = yaml.load(path.read_text(encoding="utf-8"), Loader=_UniqueKeyLoader)  # noqa: S506 - a SafeLoader subclass
    except (OSError, yaml.YAMLError) as e:
        raise AgentConfigError(f"{path.name} can't be read: {e}") from None
    try:
        return AgentConfig.model_validate(raw)
    except ValidationError as e:
        lines = [f"  {'.'.join(str(p) for p in err['loc']) or '(top level)'}: {err['msg']}" for err in e.errors()]
        raise AgentConfigError(f"{path.name} is not valid:\n" + "\n".join(lines)) from None


CONFIG = load()
