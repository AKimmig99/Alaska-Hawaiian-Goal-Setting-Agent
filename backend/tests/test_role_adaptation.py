from app.coach.goal_drafts import CoachAnswers, compose_draft
from app.coach.personas import PERSONAS
from app.coach.role_profiles import FOCUS_AREAS, WORK_TYPES, focus_order, role_profile
from conftest import all_answer_paths, persona

hr = persona("imani")
sales = persona("tamsin")
de = persona("noor")


def by_index(family: str, w: int, f: int, o: int, m: int) -> CoachAnswers:
    p = role_profile(family)
    wt, focus = WORK_TYPES[w], FOCUS_AREAS[f]
    return CoachAnswers(
        work_type=wt,
        work_ids=(p.work_types[wt].options[0].id,),
        focus=focus,
        focus_id=p.focus[focus].options[o].id,
        measure_id=p.measures[m].id,
    )


def test_the_three_roles_get_clearly_different_drafts_for_identical_choices():
    for w in range(3):
        for f in range(3):  # the three focus areas every family offers with at least three chips
            drafts = [
                compose_draft(p, by_index(p.role_family, w, f, 0, 0), 0) for p in (hr, sales, de)
            ]
            assert len({d.description for d in drafts}) == 3 and len({d.measure for d in drafts}) == 3


def test_no_hr_or_sales_draft_uses_another_roles_vocabulary_in_any_focus():
    for family, ids_ in (("people-hr", {"imani", "leandro"}), ("commercial-sales", {"tamsin", "rafael"})):
        patterns = role_profile(family).excluded_patterns
        assert patterns
        people = [p for p in PERSONAS if p.role_family == family]
        assert {p.id for p in people} == ids_
        for person in people:
            for answers in all_answer_paths(person):
                for v in range(2):
                    d = compose_draft(person, answers, v)
                    text = f"{d.description} {d.measure} {d.sizing_note}"
                    for p in patterns:
                        assert not p.search(text), (person.id, answers)


def test_the_ai_pattern_does_not_trip_on_ordinary_words():
    ai = role_profile("people-hr").excluded_patterns[-1]
    assert ai.pattern == r"\bAI\b"
    for word in ("aisle", "again", "maintain", "Aisle"):
        assert not ai.search(word)
    assert ai.search("use AI tools")


def test_role_vocabulary_shows_up_where_it_should():
    de_ai = compose_draft(de, by_index("data-engineering", 1, 1, 0, 0).with_(focus="technical", focus_id="ai-ml"), 0)
    assert "machine learning" in de_ai.description
    assert "people" in compose_draft(hr, by_index("people-hr", 2, 0, 0, 0), 0).description
    assert "renewals" in compose_draft(sales, by_index("commercial-sales", 2, 0, 0, 0), 0).description
    assert "data" in compose_draft(de, by_index("data-engineering", 1, 1, 0, 0), 0).description


def test_each_role_suggests_its_own_focus_first():
    assert focus_order(role_profile("people-hr"))[0] == "interpersonal"
    assert focus_order(role_profile("commercial-sales"))[0] == "operational"
    assert focus_order(role_profile("data-engineering"))[0] == "technical"
    for p in PERSONAS:
        assert len(set(focus_order(role_profile(p.role_family)))) == 4
