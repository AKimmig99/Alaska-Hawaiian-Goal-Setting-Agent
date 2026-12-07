"""Loads and checks the live coach's three editable files, and builds Pydantic models from the
two schemas, so editing a file is enough:

- instructions.md      the system prompt
- input.schema.json    what each turn sends (validated before sending)
- output.schema.json   the one reply structure (sent as structured output, validated on return)

Read at import (startup, in live mode only). A file that is missing, isn't valid JSON, or no longer
lines up with the code (steps, Career Runway labels, the option count) stops startup with a message
naming the file and the key. No model client here: this module does no network I/O.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, Any, Literal, Optional

import anthropic
from pydantic import BaseModel, ConfigDict, Field, create_model

from ..agent_config import GOAL_STEPS, AgentConfigError
from ..reference import CATEGORY_VALUES, INITIATIVES

HERE = Path(__file__).parent
SESSION_KEYS = ("role_context", "existing_goals")  # the stable prefix block; everything else is <turn_input>
KINDS = {"question", "answer_then_question", "out_of_scope", "draft"}


def _fail(name: str, where: str, why: str) -> AgentConfigError:
    return AgentConfigError(f"{name} is not valid:\n  {where}: {why}")


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


def build_model(schema: dict, name: str, file: str) -> type[BaseModel]:
    """A Pydantic model for a JSON schema written in the structured-outputs subset: objects with
    additionalProperties false and every property required (nullable via anyOf with null),
    strings (enum, maxLength), integers, booleans, arrays (items, minItems, maxItems), $defs/$ref."""
    defs = schema.get("$defs", {})
    built: dict[str, Any] = {}

    def ann(node: dict, where: str, model_name: str) -> Any:
        if "$ref" in node:
            ref = node["$ref"].removeprefix("#/$defs/")
            if ref not in defs:
                raise _fail(file, where, f"unknown $ref {node['$ref']}")
            if ref not in built:
                built[ref] = obj(defs[ref], f"$defs.{ref}", ref)
            return built[ref]
        if "anyOf" in node:
            variants = [ann(v, f"{where}.anyOf[{i}]", model_name) for i, v in enumerate(node["anyOf"]) if v.get("type") != "null"]
            nullable = any(v.get("type") == "null" for v in node["anyOf"])
            if len(variants) != 1:
                raise _fail(file, where, "anyOf must be one type, optionally with null")
            return Optional[variants[0]] if nullable else variants[0]
        t = node.get("type")
        if t == "object":
            return obj(node, where, model_name)
        if t == "string":
            base: Any = Literal[tuple(node["enum"])] if "enum" in node else str
            return Annotated[base, Field(max_length=node["maxLength"])] if "maxLength" in node and "enum" not in node else base
        if t == "integer":
            return int
        if t == "boolean":
            return bool
        if t == "array":
            if "items" not in node:
                raise _fail(file, where, "an array needs items")
            item = ann(node["items"], f"{where}.items", f"{model_name}Item")
            return Annotated[list[item], Field(min_length=node.get("minItems", 0), max_length=node.get("maxItems"))]
        raise _fail(file, where, f"unsupported type {t!r}")

    def obj(node: dict, where: str, model_name: str) -> type[BaseModel]:
        props = node.get("properties", {})
        if node.get("additionalProperties") is not False:
            raise _fail(file, where, "objects need additionalProperties: false")
        if set(node.get("required", [])) != set(props):
            raise _fail(file, where, "list every property in required (make optional ones nullable instead)")
        fields = {k: (ann(v, f"{where}.{k}", f"{model_name}_{k}"), ...) for k, v in props.items()}
        return create_model(model_name, __base__=_Strict, **fields)

    return obj(schema, "(top level)", name)


def _load_json(file: str) -> dict:
    try:
        data = json.loads((HERE / file).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise AgentConfigError(f"{file} can't be read: {e}") from None
    if not isinstance(data, dict):
        raise _fail(file, "(top level)", "must be a JSON object")
    data.pop("$comment", None)
    return data


def _enum(schema: dict, file: str, *path: str) -> list:
    node: Any = schema
    for p in path:
        node = node.get(p) if isinstance(node, dict) else None
    if isinstance(node, dict) and "anyOf" in node:
        node = next(v for v in node["anyOf"] if v.get("type") != "null")
    if not isinstance(node, dict) or "enum" not in node:
        raise _fail(file, ".".join(path), "missing enum")
    return node["enum"]


def _check_output(s: dict) -> int:
    f = "output.schema.json"
    if set(_enum(s, f, "properties", "kind")) != KINDS:
        raise _fail(f, "properties.kind", f"enum must be exactly {sorted(KINDS)} (the reply kinds the coach handles)")
    if _enum(s, f, "properties", "step") != GOAL_STEPS[1:]:
        raise _fail(f, "properties.step", f"enum must be exactly {GOAL_STEPS[1:]} (the interview steps)")
    if set(_enum(s, f, "$defs", "Draft", "properties", "category")) != set(CATEGORY_VALUES):
        raise _fail(f, "$defs.Draft.properties.category", "enum must be Career Runway's exact category labels")
    if set(_enum(s, f, "$defs", "Draft", "properties", "initiatives", "items")) != set(INITIATIVES):
        raise _fail(f, "$defs.Draft.properties.initiatives", "enum must be Career Runway's exact initiative labels")
    opts = s["properties"].get("options", {})
    if opts.get("minItems") is None or opts.get("minItems") != opts.get("maxItems"):
        raise _fail(f, "properties.options", "minItems and maxItems must be set and equal (the fixed option count)")
    return int(opts["minItems"])


def _check_input(s: dict) -> None:
    f = "input.schema.json"
    if _enum(s, f, "properties", "current_step") != GOAL_STEPS:
        raise _fail(f, "properties.current_step", f"enum must be exactly {GOAL_STEPS}")
    if set(_enum(s, f, "properties", "event", "properties", "type")) != {"start", "choice", "text", "another_draft", "change_focus"}:
        raise _fail(f, "properties.event.type", "enum must be exactly start, choice, text, another_draft, change_focus")
    for key in SESSION_KEYS:  # sent in the stable <session_context> block, so they must be described and required
        if key not in s.get("properties", {}) or key not in s.get("required", []):
            raise _fail(f, f"properties.{key}", "missing: role_context and existing_goals are sent in the <session_context> block")


def _load_instructions() -> str:
    try:
        text = (HERE / "instructions.md").read_text(encoding="utf-8").strip()
    except OSError as e:
        raise AgentConfigError(f"instructions.md can't be read: {e}") from None
    for tag in ("<turn_input>", "<session_context>"):
        if tag not in text:
            raise _fail("instructions.md", "(text)", f"must tell the model about the {tag} block")
    return text


INSTRUCTIONS = _load_instructions()
OUTPUT_SCHEMA = _load_json("output.schema.json")
INPUT_SCHEMA = _load_json("input.schema.json")
OPTION_COUNT = _check_output(OUTPUT_SCHEMA)
_check_input(INPUT_SCHEMA)
LiveOutput = build_model(OUTPUT_SCHEMA, "LiveOutput", "output.schema.json")
LiveInput = build_model(INPUT_SCHEMA, "LiveInput", "input.schema.json")
# What the API is sent: the same schema with the constraints structured outputs can't enforce
# (lengths, item counts) moved into descriptions. The Pydantic model above still enforces them.
API_OUTPUT_FORMAT = {"type": "json_schema", "schema": anthropic.transform_schema(OUTPUT_SCHEMA)}

__all__ = ["API_OUTPUT_FORMAT", "INSTRUCTIONS", "LiveInput", "LiveOutput", "OPTION_COUNT", "SESSION_KEYS", "build_model"]
