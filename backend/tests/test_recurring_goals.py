"""Recurring-goal threads: found on the person's own goals, by wording, explained, never merged
across unrelated goals."""

from __future__ import annotations

import sf_mock

import itertools
import random
import re

from app.careerrunway import FiledGoal
from app.patterns import find_threads
from app.patterns.recurring import ALIASES, stem, tokens, _weights, match

cr = sf_mock.own
STEP_PATTERN = re.compile(r"\b(C|P|AP|L|SL)\d\b|\bEL\b")
FAMILY = {"noor": "data-engineering", "ken": "data-engineering", "imani": "people-hr", "leandro": "people-hr", "tamsin": "commercial-sales", "rafael": "commercial-sales"}


def threads(pid: str):
    return find_threads(cr.goals_for(pid), FAMILY[pid], 2027)


def goal(ref: str, year: int, text: str) -> FiledGoal:
    return FiledGoal(ref, "x", year, f"{year} Delivering Outcomes", text, None, "", f"{year}-01-01", f"{year}-12-31", "On Track", (), f"{year}-01-01", year - 2020, 1, f"{year - 1}-09-01", f"{year}-12-31")


def test_noor_has_one_strong_thread_about_python_and_spark():
    (t,) = threads("noor")
    assert {g.ref for g in t.goals} == {"G4-1018", "G5-1016", "G6-1015", "G7-1011"}
    assert t.strength == "strong" and t.consecutive == 4 and t.plan_years == (2024, 2025, 2026, 2027)
    assert t.current_ref == "G7-1011"
    assert list(t.shared_words[:2]) == ["Python", "Spark"]
    assert t.topic == "Keep getting better at Python and Spark"


def test_imani_has_one_strong_thread_about_people_analytics():
    (t,) = threads("imani")
    assert {g.ref for g in t.goals} == {"G4-1082", "G5-1083", "G6-1085", "G7-1087"}
    assert t.strength == "strong" and t.current_ref == "G7-1087"
    assert t.plan_years == (2024, 2025, 2026, 2027)
    assert t.topic == "Keep growing my people analytics skills"


def test_tamsin_has_one_strong_thread_about_negotiation():
    (t,) = threads("tamsin")
    assert {g.ref for g in t.goals} == {"G4-1089", "G5-1090", "G6-1092", "G7-1094"}
    assert t.strength == "strong" and t.current_ref == "G7-1094"
    assert t.plan_years == (2024, 2025, 2026, 2027)
    assert t.topic == "Keep getting better at contract and rate negotiation"


def test_leaders_have_no_threads():
    assert threads("ken") == [] and threads("leandro") == [] and threads("rafael") == []


def test_unrelated_goals_are_in_no_thread():
    in_threads = {g.ref for pid in ("noor", "imani", "tamsin") for t in threads(pid) for g in t.goals}
    unrelated = {
        "G4-1019", "G5-1017", "G6-1013", "G6-1014", "G7-1012",
        "G5-1084", "G6-1086", "G7-1088", "G5-1091", "G6-1093", "G7-1095",
    }
    assert not unrelated & in_threads


def test_the_margin_between_matches_and_non_matches_is_pinned():
    for pid in ("noor", "imani", "tamsin"):
        goals = cr.goals_for(pid)
        members = [{g.ref for g in t.goals} for t in threads(pid)]
        w = {g.ref: _weights(tokens(g.description, FAMILY[pid])) for g in goals}
        for a, b in itertools.combinations(goals, 2):
            if a.plan_year == b.plan_year or any({a.ref, b.ref} <= m for m in members):
                continue
            assert match(w[a.ref], w[b.ref])[0] <= 2, (a.ref, b.ref)


def test_the_same_goal_three_years_running_is_strong_and_different_skills_dont_merge():
    java = [goal(f"J{y}", y, f"Get better at Java by building one service in Java this year, {y}.") for y in (2025, 2026, 2027)]
    (t,) = find_threads(java, "data-engineering", 2027)
    assert t.strength == "strong" and "Java" in t.shared_words
    assert find_threads([goal("A", 2026, "Get better at Java by writing services."), goal("B", 2027, "Get better at Python by writing services.")], "data-engineering", 2027) == []


def test_one_goal_per_period_and_gaps_are_gentle():
    same_year = [goal("A", 2026, "Learn Spanish phrases for clients"), goal("B", 2026, "Learn more Spanish phrases for clients")]
    assert find_threads(same_year, "people-hr", 2027) == []
    (t,) = find_threads([goal("A", 2024, "Learn Spanish phrases for clients"), goal("B", 2026, "Learn Spanish phrases for clients on routes")], "people-hr", 2027)
    assert t.strength == "gentle" and t.consecutive == 1 and t.current_ref is None


def test_order_of_input_does_not_matter():
    goals = cr.goals_for("noor")
    shuffled = goals[:]
    random.Random(4).shuffle(shuffled)
    assert find_threads(shuffled, "data-engineering", 2027) == threads("noor")


def test_role_words_alone_never_make_a_match():
    hr = [goal("A", 2026, "Support HR business partners and people team leaders on every case"), goal("B", 2027, "Coach HR business partners and people team managers on each review")]
    assert find_threads(hr, "people-hr", 2027) == []
    de = [goal("A", 2026, "Own the data platform team pipelines report"), goal("B", 2027, "Review data platform team pipelines and jobs")]
    assert find_threads(de, "data-engineering", 2027) == []


def test_no_step_strings_in_what_is_shown():
    for pid in FAMILY:
        for t in threads(pid):
            assert not STEP_PATTERN.search(" ".join(t.shared_words) + " " + (t.topic or ""))


def test_highlights_mark_exactly_the_words_the_why_line_names():
    (t,) = threads("noor")
    named = {stem(w) for w in t.shared_words}
    for g in t.goals:
        marked = {g.description[s:e].lower() for s, e in t.highlights[g.ref]}
        assert marked, g.ref
        for m in marked:
            assert {stem(x) for x in ALIASES.get(m, (m,))} & named, (g.ref, m)


def test_highlights_mark_only_words_the_why_line_names_never_an_alias_under_another_word():
    def goal(ref, year, text):
        return FiledGoal(ref, "x", year, f"{year} Delivering Outcomes", text, None, "m", f"{year}-01-01", f"{year}-12-31", "On Track", (), f"{year}-01-01", year - 2020, 1, f"{year - 1}-09-01", f"{year}-12-31")

    goals = [
        goal("A-2025", 2025, "Stay calm with frustrated managers during long restructures."),
        goal("A-2026", 2026, "Stay calm with upset managers during long restructures."),
        goal("A-2027", 2027, "Stay calm and patient with frustrated managers during restructures."),
    ]
    [t] = find_threads(goals, "people-hr", 2027)
    assert "frustrated" in t.shared_words
    old = goals[1].description
    marked = {old[s:e].lower() for s, e in t.highlights["A-2026"]}
    assert "upset" not in marked  # the why line says "frustrated", so "upset" isn't highlighted
    for g in goals:
        for s, e in t.highlights[g.ref]:
            word = g.description[s:e].lower()
            assert any(word.startswith(w.lower()[:4]) for w in t.shared_words), word
