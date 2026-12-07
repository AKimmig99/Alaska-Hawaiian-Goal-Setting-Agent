"""The team insights heatmap: what share of people have at least one submitted goal in each skill
theme. Pure: no I/O.

Counts are of people, not goals: a person counts once per theme, and can count in several themes.
Suppression keeps small numbers out of the summary, and keeps them from being worked out again by
someone who knows these rules (they are in the repo):

1. Primary. A group column with fewer than MIN_PEOPLE people is hidden whole (marked at the column
   level), and any cell built from 1 to MIN_PEOPLE - 1 people is hidden.
2. Zeros. In a row with any hidden cell, zero cells are hidden too.
3. Audit, rule-aware. For a row's group sizes we release every possible world (every count from 0
   to each group's size) at once. Worlds that would publish the same row are what a reader can't
   tell apart. While some published row has a hidden cell that takes one value across all the
   worlds that publish it, every one of those worlds hides one more cell, chosen from the published
   row alone: the visible group cell with the smallest count (ties to the smaller group, then the
   later column), or, with none left, the Whole-team cell. A move hides exactly one more cell, so
   rows are settled in order of how many cells they hide: each class is complete when judged.

Hidden cells carry one marker (`hidden: true`) whatever the reason, so the marker itself narrows
nothing. Cells where everyone or no one in a group has a theme are shown: a dominance rule is a
DPIA question. Nothing here knows who used the app or the coach (CON15): the inputs are submitted
goals.
"""

from __future__ import annotations

import itertools
from collections import defaultdict
from dataclasses import dataclass
from functools import lru_cache

from .themes import THEMES, theme

MIN_PEOPLE = 5
FOCUS_THRESHOLD = 50
FOCUS_MAX = 2
WHOLE = "all"
WHOLE_LABEL = "Whole team"


@dataclass(frozen=True)
class ColumnIn:
    id: str
    label: str
    # (person_ref, theme ids across that person's current-period goals)
    people: tuple[tuple[str, frozenset[str]], ...]


def share_percent(n: int, total: int) -> int:
    """Whole percent, rounding half up."""
    if total <= 0:
        return 0
    return (200 * n + total) // (2 * total)


def _cell(column_id: str, n: int, total: int, hidden: bool) -> dict:
    if hidden:
        return {"columnId": column_id, "people": None, "share": None, "hidden": True}
    return {"columnId": column_id, "people": n, "share": share_percent(n, total), "hidden": False}


Row = tuple[int | None, ...]  # Whole team first, then each group; None is hidden


def _primary(counts: tuple[int, ...], sizes: tuple[int, ...], forced: tuple[bool, ...]) -> Row:
    whole = sum(counts)
    hidden = [0 < whole < MIN_PEOPLE]
    hidden += [f or s < MIN_PEOPLE or 0 < n < MIN_PEOPLE for n, s, f in zip(counts, sizes, forced)]
    values = (whole, *counts)
    if any(hidden):
        hidden = [h or v == 0 for h, v in zip(hidden, values)]
    return tuple(None if h else v for h, v in zip(hidden, values))


def _hide_one_more(row: Row, sizes: tuple[int, ...]) -> Row | None:
    candidates = [(row[i + 1], sizes[i], -i, i) for i in range(len(sizes)) if row[i + 1] is not None]
    if candidates:
        i = min(candidates)[3] + 1
    elif row[0] is not None:
        i = 0
    else:
        return None
    return row[:i] + (None,) + row[i + 1 :]


def _pinned(row: Row, worlds: list[tuple[int, ...]]) -> bool:
    for i, value in enumerate(row):
        if value is None and len({sum(w) if i == 0 else w[i - 1] for w in worlds}) == 1:
            return True
    return False


@lru_cache(maxsize=1024)
def release_table(sizes: tuple[int, ...], forced: tuple[bool, ...]) -> dict[tuple[int, ...], Row]:
    """The published row for every possible world of these group sizes. `forced` marks groups that
    are always hidden (a pseudo-group for anyone outside the named groups)."""
    rows = {w: _primary(w, sizes, forced) for w in itertools.product(*(range(s + 1) for s in sizes))}
    # Each move hides exactly one more cell, so a row with k hidden cells only ever receives worlds
    # from rows with k - 1. Settling rows in order of how many cells they hide means each class is
    # complete when it is judged, so nothing is hidden that the merged class didn't need.
    for level in range(len(sizes) + 2):
        classes: dict[Row, list[tuple[int, ...]]] = defaultdict(list)
        for w, r in rows.items():
            if sum(v is None for v in r) == level:
                classes[r].append(w)
        for r, worlds in classes.items():
            if _pinned(r, worlds):
                nxt = _hide_one_more(r, sizes)
                if nxt is not None:
                    for w in worlds:
                        rows[w] = nxt
    return rows


def release_row(counts: tuple[int, ...], sizes: tuple[int, ...], forced: tuple[bool, ...] | None = None) -> Row:
    return release_table(sizes, forced or (False,) * len(sizes))[counts]


def build_heatmap(whole: ColumnIn, groups: list[ColumnIn]) -> dict:
    total = len(whole.people)
    if total < MIN_PEOPLE:
        return {"minPeople": MIN_PEOPLE, "tooSmall": True, "columns": [], "rows": [], "focus": []}

    columns = [{"id": WHOLE, "label": WHOLE_LABEL, "people": total, "hidden": None}]
    for g in groups:
        small = len(g.people) < MIN_PEOPLE
        columns.append({"id": g.id, "label": g.label, "people": None if small else len(g.people), "hidden": "group-too-small" if small else None})

    rows = []
    for t in THEMES:
        def count(col: ColumnIn) -> int:
            return sum(1 for _, themes in col.people if t.id in themes)

        counts = [count(g) for g in groups]
        sizes = [len(g.people) for g in groups]
        forced = [False] * len(groups)
        rest = total - sum(sizes)
        if rest > 0:  # people outside the named groups: never shown on their own
            counts.append(count(whole) - sum(counts))
            sizes.append(rest)
            forced.append(True)
        row = release_row(tuple(counts), tuple(sizes), tuple(forced))

        cells = [_cell(WHOLE, row[0] or 0, total, row[0] is None)]
        for g, value in zip(groups, row[1:]):
            cells.append(_cell(g.id, value or 0, len(g.people), value is None))
        rows.append({"theme": {"id": t.id, "label": t.label, "description": t.description}, "cells": cells})

    heatmap = {"minPeople": MIN_PEOPLE, "tooSmall": False, "columns": columns, "rows": rows}
    heatmap["focus"] = focus_summary(heatmap)
    return heatmap


def focus_summary(heatmap: dict) -> list[dict]:
    """Up to two themes where at least half the team has a goal, highest share first."""
    if heatmap.get("tooSmall"):
        return []
    total = heatmap["columns"][0]["people"]
    order = {t.id: i for i, t in enumerate(THEMES)}
    picks = []
    for row in heatmap["rows"]:
        whole = row["cells"][0]
        if not whole["hidden"] and whole["share"] >= FOCUS_THRESHOLD:
            picks.append((row["theme"]["id"], whole))
    picks.sort(key=lambda p: (-p[1]["share"], order[p[0]]))
    return [
        {
            "themeId": tid,
            "label": theme(tid).label,
            "people": cell["people"],
            "total": total,
            "share": cell["share"],
            "text": theme(tid).support,
        }
        for tid, cell in picks[:FOCUS_MAX]
    ]
