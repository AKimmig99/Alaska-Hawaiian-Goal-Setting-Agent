"""Match a person's SuccessFactors title to a job description (exact normalised title, else the alias map)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from .clean import load_yaml_unique
from .model import AMBIGUOUS, OK, RoleContextRecord
from .titles import normalise_title

DEFAULT_ALIASES_FILE = Path(__file__).with_name("aliases.yaml")


class _Repo(Protocol):
    def get(self, key: str) -> RoleContextRecord | None: ...


@dataclass(frozen=True)
class Match:
    outcome: str  # "matched" | "unmatched"
    record: RoleContextRecord | None  # set only when matched
    via: str | None  # "exact" | "alias" when matched, else None
    reason: str | None  # model.UNMATCHED_REASONS when unmatched, else None


def load_aliases(path: str | Path | None = None) -> dict[str, str]:
    """{normalised user title: normalised JD title}. Errors (ValueError) name the file and the key, never
    anything else: an unknown top-level key, a key listed twice (also after normalising), a non-string entry,
    or a chain (a right-hand side that is itself a left-hand side)."""
    p = Path(path) if path is not None else DEFAULT_ALIASES_FILE
    name = p.name
    raw = load_yaml_unique(p)
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError(f"{name}: expected a mapping with an 'aliases' key")
    for key in raw:
        if key != "aliases":
            raise ValueError(f"{name}: unknown key {key!r}")
    entries = raw.get("aliases") or {}
    if not isinstance(entries, dict):
        raise ValueError(f"{name}: 'aliases' must be a mapping")
    out: dict[str, str] = {}
    for user, jd in entries.items():
        if not isinstance(user, str) or not isinstance(jd, str):
            raise ValueError(f"{name}: alias {user!r} must map a title to a title")
        k, v = normalise_title(user), normalise_title(jd)
        if not k or not v:
            raise ValueError(f"{name}: alias {user!r} has an empty title")
        if k in out:
            raise ValueError(f"{name}: alias {user!r} is listed twice")
        out[k] = v
    for user, jd in entries.items():
        if normalise_title(jd) in out:
            raise ValueError(f"{name}: alias {user!r} points at another alias (no chains)")
    return out


def match_role(user_title: str | None, repo: _Repo, aliases: dict[str, str]) -> Match:
    key = normalise_title(user_title or "")
    if not key:
        return Match("unmatched", None, None, "no_title")
    record, via = repo.get(key), "exact"
    if record is None and key in aliases:
        record, via = repo.get(aliases[key]), "alias"
    if record is None:
        return Match("unmatched", None, None, "no_match")
    if record.status == AMBIGUOUS:
        return Match("unmatched", None, None, "ambiguous")
    if record.status != OK:
        return Match("unmatched", None, None, "unusable")
    return Match("matched", record, via, None)
