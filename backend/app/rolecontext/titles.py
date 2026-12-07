"""Title normalisation and grouping. The key of role_contexts, the matching rule and the job's
duplicate-title rule all go through here, so a title means the same thing everywhere."""

from __future__ import annotations

import unicodedata


def normalise_title(s: str) -> str:
    """NFKC, casefold, punctuation (and control characters) to space, zero-width characters removed,
    whitespace collapsed, stripped. 'Program-Manager' and 'program manager ' give the same key."""
    out: list[str] = []
    for c in unicodedata.normalize("NFKC", s or "").casefold():
        cat = unicodedata.category(c)
        if cat == "Cf":
            continue
        out.append(" " if cat.startswith("P") or cat in ("Cc", "Zl", "Zp") else c)
    return " ".join("".join(out).split())


def title_from_filename(filename: str) -> str:
    """The JD file's title as written: the file name minus a .docx extension, stripped."""
    name = filename[:-5] if filename.lower().endswith(".docx") else filename
    return name.strip()


def group_titles(titles: dict[str, str]) -> dict[str, list[str]]:
    """item_id -> display title  =>  normalised title -> item ids (sorted). More than one id under a
    key means the library holds two files for one title: the job writes one ambiguous row."""
    groups: dict[str, list[str]] = {}
    for item_id in sorted(titles):
        groups.setdefault(normalise_title(titles[item_id]), []).append(item_id)
    return dict(sorted(groups.items()))
