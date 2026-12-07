import asyncio
import re

from app.coach.role_profiles import role_profile
from app.coach.scripted import ScriptedCoach
from app.coach.personas import PERSONAS
from app.coach.state_machine import COPY, CoachEvent, coach_step, create_session
from conftest import DE_PATH, HR_PATH, SALES_PATH, ids, persona, run


def test_step_order():
    assert [s.step for s in run(HR_PATH, "imani")] == ["intro", "workType", "workDetail", "focus", "focusDetail", "measure", "draft"]
    end = run(DE_PATH, "noor")[-1]
    assert end.step == "draft" and end.prompt is None
    assert end.proposal and end.proposal.description.startswith("Develop hands-on depth in data quality and observability")


def test_intro_says_nothing_is_applied_unless_chosen():
    started = run([CoachEvent("start")])[1]
    assert started.transcript[0].text.startswith("Hi Noor.")
    assert "Nothing is applied unless you choose it." in started.transcript[0].text


def test_invalid_events_return_the_same_session():
    intro, work_type, work_detail, focus, focus_detail, measure, draft = run(HR_PATH, "imani")
    make = ids()

    def same(s, e):
        assert coach_step(s, e, make) is s, e

    same(intro, CoachEvent("choose", option_id="run"))
    same(intro, CoachEvent("regenerate"))
    same(work_type, CoachEvent("choose", option_id="nope"))
    same(work_type, CoachEvent("text", text="my own thing"))
    same(work_type, CoachEvent("revise"))
    same(work_detail, CoachEvent("text", text="   "))
    same(work_detail, CoachEvent("text", text="..."))
    same(work_detail, CoachEvent("text", text="x" * 91))  # over the composer's limit: rejected, never cut
    same(work_detail, CoachEvent("choose", option_id="er-process"))  # multi step wants chooseMany
    same(work_detail, CoachEvent("chooseMany", option_ids=("er-process", "nope")))
    same(work_detail, CoachEvent("chooseMany", option_ids=()))
    same(focus, CoachEvent("text", text="leadership please"))
    same(focus, CoachEvent("choose", option_id="hard-conversations"))
    same(focus_detail, CoachEvent("chooseMany", option_ids=("hard-conversations",)))
    same(measure, CoachEvent("choose", option_id="nope"))
    same(draft, CoachEvent("choose", option_id="survey-pulse"))
    same(draft, CoachEvent("start"))


def test_multi_select_accepts_one_to_three_and_rejects_four():
    work_detail = run(HR_PATH, "imani")[2]
    opts = [o.id for o in role_profile("people-hr").work_types["run"].options]
    make = ids()
    for n in (1, 2, 3):
        assert coach_step(work_detail, CoachEvent("chooseMany", option_ids=tuple(opts[:n])), make).step == "focus"
    assert coach_step(work_detail, CoachEvent("chooseMany", option_ids=tuple(opts[:4])), make) is work_detail


def test_free_text_is_accepted_where_offered_and_shapes_the_draft():
    end = run([
        CoachEvent("start"),
        CoachEvent("choose", option_id="project"),
        CoachEvent("text", text="Our data catalog clean-up."),
        CoachEvent("choose", option_id="interpersonal"),
        CoachEvent("text", text="Reassuring nervous first-time presenters!"),
        CoachEvent("text", text="Fewer written complaints"),
    ])[-1]
    assert end.step == "draft" and end.proposal
    assert "Our data catalog clean-up" in end.proposal.description
    assert "Reassuring nervous first-time presenters" in end.proposal.description
    assert "I can show progress on Fewer written complaints" in end.proposal.measure
    assert end.transcript[-2].text == "Fewer written complaints"


def test_regenerate_cycles_and_is_honest_when_it_wraps():
    draft = run(HR_PATH, "imani")[-1]
    make = ids()
    b = coach_step(draft, CoachEvent("regenerate"), make)
    assert b.variant == 1 and b.proposal.description != draft.proposal.description
    assert b.transcript[-1].text == COPY.another_angle
    a = coach_step(b, CoachEvent("regenerate"), make)
    assert a.variant == 0 and a.proposal.description == draft.proposal.description
    assert a.transcript[-1].text == COPY.wrapped


def test_revise_returns_to_focus_and_keeps_the_work_answers():
    r = coach_step(run(HR_PATH, "imani")[-1], CoachEvent("revise"), ids())
    assert r.step == "focus" and r.proposal is None and r.prompt.kind == "cards"
    assert r.answers.work_type == "run" and r.answers.work_ids == ("er-process", "coaching", "analytics")
    assert r.answers.focus is None and r.answers.measure_id is None


def test_restart_resets():
    r = coach_step(run(HR_PATH, "imani")[-1], CoachEvent("restart"), ids())
    assert r.step == "workType" and r.proposal is None and r.answers.work_type is None
    assert len(r.transcript) == 2


def test_determinism():
    assert run(HR_PATH, "imani") == run(HR_PATH, "imani")
    assert run(DE_PATH, "noor") == run(DE_PATH, "noor")


def test_suggested_focus_first_and_tagged():
    hr = run(HR_PATH, "imani")[3].prompt
    assert hr.options[0].id == "interpersonal" and hr.options[0].tag == COPY.suggested_tag
    assert run(DE_PATH, "noor")[3].prompt.options[0].id == "technical"


def test_messages_never_name_a_step_and_messages_avoid_other_roles_vocabulary():
    for p in PERSONAS:
        path = {"people-hr": HR_PATH, "commercial-sales": SALES_PATH}.get(p.role_family, DE_PATH)
        states = run([*path, CoachEvent("regenerate"), CoachEvent("regenerate"), CoachEvent("revise")], p.id)
        patterns = role_profile(p.role_family).excluded_patterns
        for m in states[-1].transcript:
            assert p.career_step not in m.text
            assert not re.search(r"\b(C|P|AP|L|SL)\d\b", m.text)
            if m.role == "coach":
                assert not any(x.search(m.text) for x in patterns), m.text
        for s in states:
            for text in _prompt_texts(s):
                assert not any(x.search(text) for x in patterns), text


def _prompt_texts(s):
    if not s.prompt:
        return []
    p = s.prompt
    return [p.question, p.text_placeholder or "", *(t for o in p.options for t in (o.label, o.description or "", o.tag or ""))]


def test_every_hr_and_sales_prompt_avoids_banned_vocabulary():
    # Every question, option label, option description and placeholder Imani and Tamsin can reach,
    # in every work type and focus area.
    for family, who in (("people-hr", "imani"), ("commercial-sales", "tamsin")):
        _every_prompt_avoids_banned_vocabulary(family, who)


def _every_prompt_avoids_banned_vocabulary(family, who):
    patterns = role_profile(family).excluded_patterns
    seen = 0
    for work in ("rhythm", "project", "run"):
        base = run([CoachEvent("start"), CoachEvent("choose", option_id=work)], who)
        work_prompt = base[-1].prompt
        first = work_prompt.options[0].id
        detail = CoachEvent("chooseMany", option_ids=(first,)) if work_prompt.kind == "multi" else CoachEvent("choose", option_id=first)
        at_focus = run([CoachEvent("start"), CoachEvent("choose", option_id=work), detail], who)
        for focus in at_focus[-1].prompt.options:
            states = run([CoachEvent("start"), CoachEvent("choose", option_id=work), detail, CoachEvent("choose", option_id=focus.id)], who)
            for s in [*base, *at_focus, *states]:
                for text in _prompt_texts(s):
                    seen += 1
                    assert not any(x.search(text) for x in patterns), text
    assert seen > 100


def test_the_draft_message_carries_the_sizing_note():
    assert run(HR_PATH, "imani")[-1].transcript[-1].text.startswith("Here's a first draft. It's sized for Professional-stage work")


def test_scripted_coach_pauses_and_skips_the_pause_for_invalid_events():
    waits: list[int] = []

    async def record(ms: int) -> None:
        waits.append(ms)

    async def go():
        coach = ScriptedCoach(delay=record)
        make = ids()
        s = create_session(persona("noor"))
        for e in DE_PATH:
            s = await coach.respond(s, e, make)
        assert s.step == "draft"
        same = await coach.respond(s, CoachEvent("choose", option_id="x"), make)
        assert same is s
        reduced = ScriptedCoach(delay=record, latency=lambda _n, _p: 250)
        await reduced.respond(create_session(persona("noor")), CoachEvent("start"), ids())

    asyncio.run(go())
    assert len(waits) == len(DE_PATH) + 1
    assert waits[len(DE_PATH) - 1] == 1700
    assert all(450 <= w <= 1400 for w in waits[: len(DE_PATH) - 1])
    assert waits[-1] == 250
