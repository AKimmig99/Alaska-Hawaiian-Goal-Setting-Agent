"""The people the app can act as, read from personas.yaml at startup: the four demo people (two
individual contributors and their two managers) and any persona added there. Invented: names,
managers and details are illustrative, not employee data.

Career step is shown on the role card (it comes from the HR profile), but the coach only ever
talks about career stage (DR20).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .agent_config import CONFIG, _UniqueKeyLoader

PERSONAS_PATH = Path(__file__).with_name("personas.yaml")
DEFAULT_PERSONA_ID = "noor"  # who the demo opens as; pinned here, and personas.yaml must contain them


class PersonasError(RuntimeError):
    pass


@dataclass(frozen=True)
class Manager:
    first_name: str
    last_name: str
    title: str


@dataclass(frozen=True)
class Persona:
    id: str
    first_name: str
    last_name: str
    initials: str
    role_title: str
    role_family: str  # "data-engineering" | "people-hr" | "commercial-sales"
    career_step: str
    career_stage: str
    division: str
    team: str
    base: str
    manager: Manager
    # Shown on the role card when the role sits outside the pilot population.
    illustrative_note: str | None

    @property
    def sf_user_id(self) -> str:
        """The person's SuccessFactors userId. The demo people are only in the mock, where it equals
        the persona id. Live, this comes from SSO, never from the persona header (see identity.py)."""
        return self.id


class _M(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ManagerEntry(_M):
    first_name: str = Field(min_length=1)
    last_name: str = Field(min_length=1)
    title: str = Field(min_length=1)
    persona: str | None = None  # the id of another persona who is this manager


class PersonaEntry(_M):
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]*$")
    first_name: str = Field(min_length=1)
    last_name: str = Field(min_length=1)
    initials: str = Field(min_length=1, max_length=3)
    role_title: str = Field(min_length=1)
    role_family: str
    career_step: str = Field(pattern=r"^[A-Z]\d+$")
    career_stage: str
    division: str = Field(min_length=1)
    team: str = Field(min_length=1)
    base: str = Field(min_length=1)
    manager: ManagerEntry
    illustrative_note: str | None  # required, so "none" is written down: null


class PersonasFile(_M):
    version: Literal[1]
    personas: list[PersonaEntry] = Field(min_length=1)


def _fail(lines: list[str]) -> PersonasError:
    return PersonasError(f"{PERSONAS_PATH.name} is not valid:\n" + "\n".join(f"  {line}" for line in lines))


def load(path: Path = PERSONAS_PATH) -> tuple[Persona, ...]:
    """Read and check the file; every message names the file, the persona id and the key."""
    try:
        raw = yaml.load(path.read_text(encoding="utf-8"), Loader=_UniqueKeyLoader)  # noqa: S506 - a SafeLoader subclass
    except (OSError, yaml.YAMLError) as e:
        raise PersonasError(f"{path.name} can't be read: {e}") from None
    try:
        parsed = PersonasFile.model_validate(raw)
    except ValidationError as e:
        names = {i: (p.get("id") if isinstance(p, dict) else None) for i, p in enumerate((raw or {}).get("personas") or [])} if isinstance(raw, dict) else {}
        lines = []
        for err in e.errors():
            loc = err["loc"]
            if loc[:1] == ("personas",) and len(loc) > 1 and isinstance(loc[1], int):
                who = f"persona '{names.get(loc[1]) or f'#{loc[1] + 1}'}'"
                lines.append(f"{who}, {'.'.join(str(x) for x in loc[2:]) or '(entry)'}: {err['msg']}")
            else:
                lines.append(f"{'.'.join(str(x) for x in loc) or '(top level)'}: {err['msg']}")
        raise _fail(lines) from None

    problems: list[str] = []
    by_id: dict[str, PersonaEntry] = {}
    for p in parsed.personas:
        if p.id in by_id:
            problems.append(f"persona '{p.id}', id: duplicate id (ids must be unique)")
        by_id.setdefault(p.id, p)
    for p in parsed.personas:
        if p.career_stage not in CONFIG.stages:
            problems.append(f"persona '{p.id}', career_stage: '{p.career_stage}' is not a stage; use one of {list(CONFIG.stages)}")
        if p.role_family not in CONFIG.role_profiles:
            problems.append(
                f"persona '{p.id}', role_family: '{p.role_family}' has no role_profiles entry in agent_config.yaml; "
                f"use one of {list(CONFIG.role_profiles)} or add the family (README, 'Adding a role family')"
            )
        ref = p.manager.persona
        if ref is not None:
            boss = by_id.get(ref)
            if boss is None:
                problems.append(f"persona '{p.id}', manager.persona: '{ref}' is not a persona id in this file; use one of {list(by_id)}")
            elif (boss.first_name, boss.last_name, boss.role_title) != (p.manager.first_name, p.manager.last_name, p.manager.title):
                problems.append(
                    f"persona '{p.id}', manager: says {p.manager.first_name} {p.manager.last_name}, {p.manager.title}, "
                    f"but persona '{ref}' is {boss.first_name} {boss.last_name}, {boss.role_title}"
                )
    if DEFAULT_PERSONA_ID not in by_id:
        problems.append(f"default persona '{DEFAULT_PERSONA_ID}' is not in the file; the demo opens as them, so keep that persona (ids found: {list(by_id)})")
    if problems:
        raise _fail(problems)
    return tuple(
        Persona(
            **{f: getattr(p, f) for f in Persona.__dataclass_fields__ if f != "manager"},
            manager=Manager(p.manager.first_name, p.manager.last_name, p.manager.title),
        )
        for p in parsed.personas
    )


PERSONAS: tuple[Persona, ...] = load()



def get_persona(persona_id: str) -> Persona | None:
    return next((p for p in PERSONAS if p.id == persona_id), None)
