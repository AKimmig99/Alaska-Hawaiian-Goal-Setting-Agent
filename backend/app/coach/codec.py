"""A coach session as JSON text and back, so the session can live in the database (app/coach/sessions.py).

The session is a tree of frozen dataclasses (tuples, optionals, strings, numbers), so one reflective codec
covers it, and a field added to any of them is carried without touching this file. Two things are not
copied as they are: the persona is stored by id and looked up again (personas live in code, and the session
must not freeze a copy of them), and nothing is ever unpickled: decoding builds only the dataclasses named
by the type hints.
"""

from __future__ import annotations

import dataclasses
import json
import types
import typing
from typing import Any

from ..rolecontext.model import ExistingGoal, RoleContext
from .goal_drafts import CoachAnswers, DraftProposal
from .live.state import LiveState
from .personas import Manager, Persona, get_persona
from .reflection import ReflectContext, ReflectState
from .smart_observations import SmartObservation
from .state_machine import CoachMessage, CoachPrompt, CoachSession, PromptOption

_NAMESPACE = {
    c.__name__: c
    for c in (CoachSession, CoachMessage, CoachPrompt, PromptOption, CoachAnswers, DraftProposal, SmartObservation, ReflectState, ReflectContext, LiveState, RoleContext, ExistingGoal, Manager)
}
_hints: dict[type, dict[str, Any]] = {}


class SessionDecodeError(ValueError):
    """The stored text isn't a session this code understands (its message never carries the text)."""


def _fields(cls: type) -> dict[str, Any]:
    if cls not in _hints:
        _hints[cls] = typing.get_type_hints(cls, globalns={**vars(__import__(cls.__module__, fromlist=["_"])), **_NAMESPACE})
    return _hints[cls]


def _encode(value: Any) -> Any:
    if isinstance(value, Persona):
        # A persona in personas.yaml is stored by id (personas live in code); a pilot person's generic profile isn't there, so it is
        # stored whole (it holds a first name and no other personal data).
        return value.id if get_persona(value.id) == value else {f.name: _encode(getattr(value, f.name)) for f in dataclasses.fields(value)}
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {f.name: _encode(getattr(value, f.name)) for f in dataclasses.fields(value)}
    if isinstance(value, (tuple, list)):
        return [_encode(v) for v in value]
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    raise TypeError(f"coach session field of type {type(value).__name__} can't be stored")


def _decode(tp: Any, value: Any) -> Any:
    origin = typing.get_origin(tp)
    if origin in (typing.Union, types.UnionType):
        args = [a for a in typing.get_args(tp) if a is not type(None)]
        if value is None:
            return None
        return _decode(args[0], value)
    if tp is Persona and isinstance(value, dict):
        hints = _fields(Persona)
        return Persona(**{f.name: _decode(hints[f.name], value[f.name]) for f in dataclasses.fields(Persona)})
    if tp is Persona:
        persona = get_persona(value)
        if persona is None:
            raise SessionDecodeError("unknown persona")
        return persona
    if origin is tuple:
        item = typing.get_args(tp)[0]
        return tuple(_decode(item, v) for v in value)
    if dataclasses.is_dataclass(tp):
        hints = _fields(tp)
        return tp(**{f.name: _decode(hints[f.name], value[f.name]) for f in dataclasses.fields(tp) if f.name in value})
    return value


def dumps(session: CoachSession) -> str:
    return json.dumps(_encode(session), ensure_ascii=True, separators=(",", ":"))


def loads(text: str) -> CoachSession:
    try:
        return _decode(CoachSession, json.loads(text))
    except SessionDecodeError:
        raise
    except Exception as e:  # noqa: BLE001 - a stored session from another version of the code: treat as gone
        raise SessionDecodeError(type(e).__name__) from None
