"""The scripted "Talk it through" reflection: support, not assessment."""

from __future__ import annotations

import sf_mock

import asyncio
import re

from app.coach.goal_form import save_block_reason
from app.coach.reflection import COPY, FOLLOW_UPS, PROGRESS, ReflectContext, create_reflection, reflect_step
from app.coach.role_profiles import role_profile
from app.coach.scripted import ScriptedCoach
from app.coach.state_machine import CoachEvent
from app.patterns import find_threads

from conftest import ids, persona

cr = sf_mock.own
STEP_PATTERN = re.compile(r"\b(C|P|AP|L|SL)\d\b|\bEL\b")
BANNED = re.compile(r"\bfail|streak|score|behind|should have|filed|synced|\bsent\b|updated in Career Runway", re.I)


def context(pid: str) -> ReflectContext:
    p = persona(pid)
    (t,) = find_threads(cr.goals_for(pid), p.role_family, 2027)
    newest = t.goals[-1]
    return ReflectContext(t.id, t.plan_years, t.topic, newest.description, t.current_ref, newest.category, newest.initiatives)


def start(pid: str):
    make = ids()
    s = create_reflection(persona(pid), context(pid))
    return reflect_step(s, CoachEvent("start"), make), make


def walk(pid: str, *choices: str):
    s, make = start(pid)
    for c in choices:
        s = reflect_step(s, CoachEvent("choose", option_id=c), make)
    return s, make


def every_path(pid: str):
    family = persona(pid).role_family
    for prog, _, _ in PROGRESS:
        for f in FOLLOW_UPS[family][prog].options:
            for angle in ("narrow", "milestone", "different", "keep"):
                yield (prog, f.id, angle)


def test_noor_intro_is_pinned():
    s, _ = start("noor")
    assert s.transcript[0].text == (
        "Hi Noor. You've had a goal like this in your goals for 2024, 2025, 2026 and 2027. "
        'Your most recent version starts: "Keep getting better at Python and Spark." '
        "This isn't a check-up. I'll ask how it's gone, then we can look at a next step or keep it as it is. Nothing is applied unless you choose it."
    )
    assert s.step == "reflectProgress" and s.prompt is not None and s.prompt.question == COPY.progress


def test_noor_default_path_is_pinned():
    s, _ = walk("noor", "stalled", "project-work", "narrow")
    assert s.step == "draft" and s.proposal is not None
    assert s.proposal.description == (
        "Take one focused step on my goal to keep getting better at Python and Spark: "
        "one piece of work I can finish this year, agreed with Ken, so the progress shows in the work itself."
    )
    assert "Each month, I block out focus time for it and protect it." in s.proposal.measure
    assert COPY.revision_note(2027) in s.transcript[-1].text


def test_the_new_families_have_one_thread_and_a_pinned_next_step():
    s, _ = walk("imani", "stalled", "no-task", "narrow")
    assert s.proposal.description == (
        "Take one focused step on my goal to keep growing my people analytics skills: "
        "one piece of work I can finish this year, agreed with Leandro, so the progress shows in the work itself."
    )
    assert "Each quarter, I agree one real situation to practice on with Leandro." in s.proposal.measure
    s, _ = walk("tamsin", "progress", "independent", "milestone")
    assert s.proposal.description.startswith("Take my goal to keep getting better at contract and rate negotiation a step further")
    assert "agreed with Rafael" in s.proposal.measure


def test_every_path_keeps_the_rules():
    focus = {"noor": "Python and Spark", "imani": "people analytics", "tamsin": "contract and rate negotiation"}
    for pid in ("noor", "imani", "tamsin"):
        p = persona(pid)
        patterns = role_profile(p.role_family).excluded_patterns
        for path in every_path(pid):
            s, make = walk(pid, *path)
            if path[-1] == "keep":
                assert s.step == "reflectDone" and s.proposal is None and s.transcript[-1].text == COPY.keep
                continue
            for _ in range(3):
                pr = s.proposal
                assert pr is not None
                assert save_block_reason(pr.description, pr.measure) is None
                assert "{" not in pr.description + pr.measure
                assert not STEP_PATTERN.search(pr.description + " " + pr.measure)
                assert "walk two teammates through" in pr.measure
                assert focus[pid] in pr.description
                assert not any(x.search(pr.description + " " + pr.measure) for x in patterns)
                s = reflect_step(s, CoachEvent("regenerate"), make)
            for m in s.transcript:
                assert not BANNED.search(m.text), m.text
                assert not STEP_PATTERN.search(m.text)


def test_invalid_events_return_the_same_session():
    s, make = start("noor")
    for e in (CoachEvent("text", text="hi"), CoachEvent("chooseMany", option_ids=("stalled",)), CoachEvent("choose", option_id="nope"), CoachEvent("regenerate"), CoachEvent("revise"), CoachEvent("start")):
        assert reflect_step(s, e, make) is s


def test_regenerate_cycles_three_angles_then_says_so():
    s, make = walk("noor", "progress", "independent", "milestone")
    seen = [s.proposal.description]
    for _ in range(2):
        s = reflect_step(s, CoachEvent("regenerate"), make)
        seen.append(s.proposal.description)
        assert s.transcript[-1].text == COPY.another
    assert len(set(seen)) == 3
    s = reflect_step(s, CoachEvent("regenerate"), make)
    assert s.transcript[-1].text == COPY.wrapped and s.proposal.description == seen[0]


def test_revise_returns_to_next_step_and_restart_is_fresh():
    s, make = walk("noor", "unsure", "check-in", "milestone")
    r = reflect_step(s, CoachEvent("revise"), make)
    assert r.step == "reflectNext" and r.reflection.progress == "unsure" and r.reflection.follow == "check-in"
    assert r.prompt.question == COPY.revise
    tagged = [o.id for o in r.prompt.options if o.tag]
    assert tagged == ["milestone"]
    fresh = reflect_step(s, CoachEvent("restart"), make)
    assert fresh.step == "reflectProgress" and fresh.reflection.progress is None and fresh.proposal is None


def test_the_draft_takes_its_time_like_the_goal_coach():
    waits: list[int] = []

    async def record(ms: int) -> None:
        waits.append(ms)

    s, make = walk("noor", "stalled", "project-work")
    coach = ScriptedCoach(delay=record)
    asyncio.run(coach.respond(s, CoachEvent("choose", option_id="narrow"), make))
    assert waits == [1700]
