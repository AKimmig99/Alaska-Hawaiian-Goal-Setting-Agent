"""Loads and checks allowlist.yaml, and checks attribute values against it. No OpenTelemetry here.

The same rules serve the span wrapper (which leaves out a value that fails) and the export filter
(which drops a whole span that fails), so the two lines of defence can't drift apart.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

PATH = Path(__file__).with_name("allowlist.yaml")
TYPES = {"string", "int", "bool", "string_list"}
MAX_STRING = 256


MAX_REGEX_LENGTH = 64  # the longest value a regex may match; a hex hash (`hash: true`) may go to 128
MAX_HASH_LENGTH = 128
_PLAIN = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-")
_HEX = set("0123456789abcdef")


def _same_group(a: str, b: str) -> bool:
    return a <= b and any(a in g and b in g for g in ("abcdefghijklmnopqrstuvwxyz", "ABCDEFGHIJKLMNOPQRSTUVWXYZ", "0123456789"))


def closed_regex(pattern: str) -> tuple[int, set[str]]:
    """Checks that a regex is closed: anchored, made only of plain characters and character classes
    (letters, digits, ".", "_", "-", and ranges inside one of a-z, A-Z or 0-9), each repeated a
    bounded number of times ({n}, {m,n} or ?). Returns (the longest value it can match, the
    characters it can match); raises ValueError naming what isn't allowed. No spaces, no \\D or other
    escapes beyond \\. \\- \\_, no [^...], no ranges like !-~, no +, * or open-ended {m,}."""
    if not (pattern.startswith("^") and pattern.endswith("$")):
        raise ValueError("a regex must be anchored with ^ and $")
    body, i, total, chars = pattern[1:-1], 0, 0, set()
    if not body:
        raise ValueError("an empty regex")
    while i < len(body):
        c = body[i]
        if c == "[":
            end = body.find("]", i + 1)
            if end == -1:
                raise ValueError("an unclosed character class")
            inner, atom, j = body[i + 1 : end], set(), 0
            if not inner or inner.startswith("^"):
                raise ValueError("a negated or empty character class")
            while j < len(inner):
                if inner[j] not in _PLAIN:
                    raise ValueError(f"{inner[j]!r} in a character class (only letters, digits, '.', '_', '-')")
                if j + 2 < len(inner) and inner[j + 1] == "-":
                    lo, hi = inner[j], inner[j + 2]
                    if not _same_group(lo, hi):
                        raise ValueError(f"the range {lo}-{hi} (ranges stay inside a-z, A-Z or 0-9)")
                    atom |= {chr(x) for x in range(ord(lo), ord(hi) + 1)}
                    j += 3
                else:
                    atom.add(inner[j])
                    j += 1
            i = end + 1
        elif c == "\\":
            if body[i + 1 : i + 2] not in (".", "-", "_"):
                raise ValueError(f"the escape \\{body[i + 1 : i + 2]} (only \\. \\- \\_)")
            atom, i = {body[i + 1]}, i + 2
        elif c in _PLAIN and c != ".":
            atom, i = {c}, i + 1
        else:
            raise ValueError(f"{c!r} (only plain characters and character classes)")
        top = 1
        if body[i : i + 1] == "?":
            i += 1
        elif body[i : i + 1] == "{":
            end = body.find("}", i)
            parts = body[i + 1 : end].split(",") if end != -1 else []
            if not (1 <= len(parts) <= 2 and all(p.isdigit() for p in parts) and int(parts[0]) <= int(parts[-1])):
                raise ValueError("a repeat must be {n} or {m,n}")
            top, i = int(parts[-1]), end + 1
        elif body[i : i + 1] in ("+", "*"):
            raise ValueError("an unbounded repeat (+ or *): use {m,n}")
        total += top
        chars |= atom
    return total, chars


class TelemetryConfigError(RuntimeError):
    pass


@dataclass(frozen=True)
class Rule:
    type: str
    enum: frozenset[str] | None = None
    regex: re.Pattern[str] | None = None
    min: int | None = None
    max: int | None = None
    max_items: int | None = None

    def ok(self, value: Any) -> bool:
        if self.type == "bool":
            return type(value) is bool
        if self.type == "int":
            return type(value) is int and self.min <= value <= self.max  # type: ignore[operator]
        if self.type == "string":
            return isinstance(value, str) and self._string_ok(value)
        if self.type == "string_list":
            return (
                isinstance(value, (list, tuple))
                and 0 < len(value) <= (self.max_items or 0)
                and all(isinstance(v, str) and self.enum is not None and v in self.enum for v in value)
            )
        return False

    def _string_ok(self, value: str) -> bool:
        if len(value) > MAX_STRING:
            return False
        if self.enum is not None:
            return value in self.enum
        return self.regex is not None and self.regex.fullmatch(value) is not None


@dataclass(frozen=True)
class AllowList:
    resource: Mapping[str, Rule]
    spans: Mapping[str, frozenset[str]]
    attributes: Mapping[str, Rule]
    forbidden: frozenset[str]
    audit_events: Mapping[str, str] = field(default_factory=dict)  # event type -> the span that carries it

    def value_ok(self, key: str, value: Any) -> bool:
        rule = self.attributes.get(key)
        return rule is not None and key not in self.forbidden and rule.ok(value)

    def span_violation(self, name: str, attributes: Mapping[str, Any]) -> str | None:
        """The first rule a span breaks, as a category (never the offending text), or None."""
        if name not in self.spans:
            return "unknown_span"
        for key, value in attributes.items():
            if key in self.forbidden:
                return "forbidden_key"
            if key not in self.spans[name]:
                return "unknown_key"
            if not self.attributes[key].ok(value):
                return "invalid_value"
        return None

    def resource_violation(self, attributes: Mapping[str, Any]) -> str | None:
        if set(attributes) != set(self.resource):
            return "resource_keys"
        if not all(self.resource[k].ok(v) for k, v in attributes.items()):
            return "resource_value"
        return None


def _rule(key: str, raw: Any, where: str) -> Rule:
    def fail(why: str) -> TelemetryConfigError:
        return TelemetryConfigError(f"allowlist.yaml is not valid:\n  {where}.{key}: {why}")

    if not isinstance(raw, dict) or raw.get("type") not in TYPES:
        raise fail(f"needs a type, one of {sorted(TYPES)}")
    t = raw["type"]
    unknown = set(raw) - {"type", "enum", "regex", "min", "max", "max_items", "hash"}
    if unknown:
        raise fail(f"unknown fields {sorted(unknown)}")
    if t == "string":
        if ("enum" in raw) == ("regex" in raw):
            raise fail("a string needs exactly one of enum or regex")
        if "regex" in raw:
            pattern = raw["regex"]
            if not isinstance(pattern, str):
                raise fail("a regex must be a string")
            try:
                longest, chars = closed_regex(pattern)
            except ValueError as e:
                raise fail(f"the regex isn't closed: {e}") from None
            limit = MAX_HASH_LENGTH if raw.get("hash") is True else MAX_REGEX_LENGTH
            if raw.get("hash") is True and not chars <= _HEX:
                raise fail("a hash regex may only match lowercase hex")
            if longest > limit:
                raise fail(f"the regex can match {longest} characters; the limit is {limit}")
            return Rule(t, regex=re.compile(pattern))
    if t in ("string", "string_list"):
        enum = raw.get("enum")
        if not isinstance(enum, list) or not enum or not all(isinstance(v, str) and v for v in enum):
            raise fail("enum must be a non-empty list of strings")
        if t == "string_list" and not (isinstance(raw.get("max_items"), int) and raw["max_items"] > 0):
            raise fail("a string_list needs max_items")
        return Rule(t, enum=frozenset(enum), max_items=raw.get("max_items"))
    if t == "int":
        if not (type(raw.get("min")) is int and type(raw.get("max")) is int and raw["min"] <= raw["max"]):
            raise fail("an int needs min and max")
        return Rule(t, min=raw["min"], max=raw["max"])
    return Rule(t)


def load(path: Path = PATH) -> AllowList:
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as e:
        raise TelemetryConfigError(f"allowlist.yaml can't be read: {e}") from None
    if not isinstance(raw, dict) or raw.get("version") != 1:
        raise TelemetryConfigError("allowlist.yaml is not valid:\n  version: must be 1")
    for section in ("resource", "spans", "attributes", "forbidden"):
        if section not in raw:
            raise TelemetryConfigError(f"allowlist.yaml is not valid:\n  {section}: missing")
    attributes = {k: _rule(k, v, "attributes") for k, v in (raw["attributes"] or {}).items()}
    resource = {k: _rule(k, v, "resource") for k, v in (raw["resource"] or {}).items()}
    forbidden = frozenset(raw["forbidden"] or [])
    clash = forbidden & set(attributes)
    if clash:
        raise TelemetryConfigError(f"allowlist.yaml is not valid:\n  forbidden: {sorted(clash)} are also allowed attributes")
    spans: dict[str, frozenset[str]] = {}
    for name, keys in (raw["spans"] or {}).items():
        missing = [k for k in keys or [] if k not in attributes]
        if missing:
            raise TelemetryConfigError(f"allowlist.yaml is not valid:\n  spans.{name}: {missing} have no rule under attributes")
        spans[name] = frozenset(keys or [])
    audit_events = dict(raw.get("audit_events") or {})
    bad = sorted(t for t, name in audit_events.items() if not isinstance(name, str) or name not in spans)
    if bad:
        raise TelemetryConfigError(f"allowlist.yaml is not valid:\n  audit_events: {bad} must name a span under spans")
    return AllowList(resource, spans, attributes, forbidden, audit_events)
