"""Finds goals a person has come back to across periods ("recurring threads").

Matching is on the wording of the Goal Description only, and every match is explained by the
words the goals share. It can be wrong, and the UI says so; the person can hide a match. Nothing
here is shown to anyone but the person (never in team views), and nothing is stored.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from ..careerrunway import FiledGoal

MIN_SHARED = 3  # shared weight needed for two goals to match
MIN_OVERLAP = 0.25  # shared weight as a share of the smaller goal's weight
SKILL_WEIGHT = 3
SHARED_WORDS_SHOWN = 4
TOPIC_MAX = 120

STOPWORDS = frozenset(
    """a about above after again against all also am an and any are as at be because been before
    being below between both but by can could did do does doing down during each few for from
    further had has have having he her here hers him his how i if in into is it its itself just
    me more most my myself no nor not now of off on once only or other our ours out over own same
    she should so some such than that the their them then there these they this those through to
    too under until up very was we were what when where which while who whom why will with would
    you your yours rather instead without within one two three four five ten twenty first second
    least each every""".split()
)

GENERIC = frozenset(
    """goal improve better get getting become build strengthen deepen grow help make keep stay use
    give take work year month quarter end january february march april may june july august
    september october november december new newer complete completing share offer check feel know
    ask time used senior junior""".split()
)

ROLE_WORDS = {
    "people-hr": frozenset("hr business partner partnering people team leader manager".split()),
    "commercial-sales": frozenset("cargo sales account customer team shipper forwarder".split()),
    "data-engineering": frozenset("data platform team engineer engineering pipeline report job flight operation".split()),
}

ALIASES = {
    "pyspark": ("python", "spark"),
    "upset": ("frustrated",),
    "angry": ("frustrated",),
    "steady": ("calm",),
    "calmer": ("calm",),
}

SKILL_TERMS = frozenset(
    """python spark java sql scala kotlin excel spanish french german japanese tableau kafka
    airflow dbt terraform kubernetes""".split()
)

_WORD = re.compile(r"[A-Za-z]+")
_SENTENCE_END = re.compile(r"[.!?]\s*$")


def stem(word: str) -> str:
    w = word.lower()
    if w.endswith("ies") and len(w) > 4:
        w = w[:-3] + "y"
    elif w.endswith("s") and not w.endswith("ss") and len(w) > 3:
        w = w[:-1]
    for suffix in ("ing", "ed", "ly"):
        if w.endswith(suffix) and len(w) - len(suffix) >= 3:
            w = w[: -len(suffix)]
            break
    if w.endswith("e") and len(w) > 3:
        w = w[:-1]
    return w


def _dropped(family: str) -> frozenset[str]:
    words = STOPWORDS | GENERIC | ROLE_WORDS.get(family, frozenset())
    return words | frozenset(stem(w) for w in words)


SKILL_STEMS = frozenset(stem(w) for w in SKILL_TERMS)


@dataclass(frozen=True)
class Token:
    stem: str
    surface: str  # the word as written, for display
    start: int
    end: int
    weight: int
    alias: bool = False  # matched through ALIASES ("upset" standing in for "frustrated")


def tokens(text: str, family: str) -> list[Token]:
    """Content words of a goal description, stemmed, with their positions."""
    dropped = _dropped(family)
    out: list[Token] = []
    for m in _WORD.finditer(text):
        raw = m.group(0)
        lower = raw.lower()
        mid_sentence = m.start() > 0 and not _SENTENCE_END.search(text[: m.start()])
        capitalised = mid_sentence and raw[0].isupper()
        for target in ALIASES.get(lower, (lower,)):
            if len(target) < 3 or target in dropped:
                continue
            s = stem(target)
            if s in dropped:
                continue
            weight = SKILL_WEIGHT if s in SKILL_STEMS or capitalised else 1
            out.append(Token(s, raw, m.start(), m.end(), weight, alias=target != lower))
    return out


def _weights(toks: list[Token]) -> dict[str, int]:
    w: dict[str, int] = {}
    for t in toks:
        w[t.stem] = max(w.get(t.stem, 0), t.weight)
    return w


def match(a: dict[str, int], b: dict[str, int]) -> tuple[int, float]:
    """(shared weight, overlap) between two goals' weighted stems."""
    shared = sum(max(a[s], b[s]) for s in a.keys() & b.keys())
    smaller = min(sum(a.values()), sum(b.values()))
    return shared, (shared / smaller if smaller else 0.0)


def matches(a: dict[str, int], b: dict[str, int]) -> bool:
    shared, overlap = match(a, b)
    return shared >= MIN_SHARED and overlap >= MIN_OVERLAP


@dataclass(frozen=True)
class RecurringThread:
    id: str  # the oldest goal's ref
    goals: tuple[FiledGoal, ...]  # oldest first
    plan_years: tuple[int, ...]
    consecutive: int  # run of consecutive plan years ending at the newest
    strength: str  # "strong" | "gentle"
    shared_words: tuple[str, ...]
    topic: str | None  # the newest goal's opening clause, as written
    current_ref: str | None  # the goal in the current period, if the thread reaches it
    highlights: dict[str, tuple[tuple[int, int], ...]]  # ref -> character spans of the shared words shown


def topic_of(description: str) -> str | None:
    """The opening clause of a goal, e.g. "Keep getting better at Python and Spark"."""
    cuts = [i for i in (description.find(d) for d in (" by ", ", ", " so ", "; ", ".")) if i > 0]
    head = (description[: min(cuts)] if cuts else description).strip()
    if len(head.split()) < 3 or len(head) > TOPIC_MAX:
        return None
    return head


def _consecutive(years: tuple[int, ...]) -> int:
    run = 1
    for i in range(len(years) - 1, 0, -1):
        if years[i] - years[i - 1] != 1:
            break
        run += 1
    return run


def _build(goals: list[FiledGoal], toks: dict[str, list[Token]], current_year: int) -> RecurringThread:
    goals = sorted(goals, key=lambda g: (g.plan_year, g.ref))
    years = tuple(sorted({g.plan_year for g in goals}))
    newest = goals[-1]
    counts: dict[str, int] = {}
    for g in goals:
        for s in {t.stem for t in toks[g.ref]}:
            counts[s] = counts.get(s, 0) + 1
    shared = {s for s, n in counts.items() if n >= 2}

    # Rank by how many goals share the word, then by where it first appears in the newest goal.
    order: dict[str, int] = {}
    surface: dict[str, str] = {}
    def display(t: Token) -> str:
        return t.surface.lower() if t.weight == 1 else t.surface

    # The word the "why" line names: as written in the newest goal that uses it directly, else (the
    # stem only ever came through an alias) the alias word itself.
    for g in reversed(goals):
        for i, t in enumerate(toks[g.ref]):
            if t.stem in shared and not t.alias and t.stem not in surface:
                surface[t.stem] = display(t)
            if g is newest and t.stem in shared:
                order.setdefault(t.stem, i)
    for g in reversed(goals):
        for t in toks[g.ref]:
            if t.stem in shared and t.stem not in surface:
                surface[t.stem] = display(t)
    ranked = sorted(shared, key=lambda s: (-counts[s], order.get(s, 10_000), s))
    shown = set(ranked[:SHARED_WORDS_SHOWN])  # highlight exactly the words the "why" line names
    consecutive = _consecutive(years)
    current = next((g.ref for g in goals if g.plan_year == current_year), None)
    return RecurringThread(
        id=goals[0].ref,
        goals=tuple(goals),
        plan_years=years,
        consecutive=consecutive,
        strength="strong" if len(years) >= 3 and consecutive >= 3 else "gentle",
        shared_words=tuple(surface[s] for s in ranked[:SHARED_WORDS_SHOWN]),
        topic=topic_of(newest.description),
        current_ref=current,
        # Highlight exactly the words the "why" line names, as written: an alias ("upset") is part of
        # the match but isn't highlighted under a word it doesn't say ("frustrated").
        highlights={
            g.ref: tuple(
                (t.start, t.end)
                for t in toks[g.ref]
                if t.stem in shown and (not t.alias or t.surface.lower() == surface[t.stem].lower())
            )
            for g in goals
        },
    )


def find_threads(goals: list[FiledGoal], role_family: str, current_year: int) -> list[RecurringThread]:
    """Groups the person's goals into threads that span two or more periods."""
    ordered = sorted(goals, key=lambda g: (g.plan_year, g.ref))
    toks = {g.ref: tokens(g.description, role_family) for g in ordered}
    weights = {ref: _weights(t) for ref, t in toks.items()}
    threads: list[list[FiledGoal]] = []
    for g in ordered:
        best: tuple[int, float, str] | None = None
        best_thread: list[FiledGoal] | None = None
        for thread in threads:
            if any(m.plan_year == g.plan_year for m in thread):
                continue  # one goal per period per thread
            for member in thread:
                shared, overlap = match(weights[g.ref], weights[member.ref])
                if shared < MIN_SHARED or overlap < MIN_OVERLAP:
                    continue
                # Higher weight, then higher overlap, then the earlier thread.
                key = (shared, overlap, thread[0].ref)
                if best is None or (key[0], key[1]) > (best[0], best[1]) or (
                    (key[0], key[1]) == (best[0], best[1]) and key[2] < best[2]
                ):
                    best, best_thread = key, thread
        if best_thread is not None:
            best_thread.append(g)
        else:
            threads.append([g])
    built = [_build(t, toks, current_year) for t in threads if len({g.plan_year for g in t}) >= 2]
    return sorted(built, key=lambda t: (t.strength != "strong", -t.plan_years[-1], t.id))
