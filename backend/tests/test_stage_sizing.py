import re

from app.coach.reference import stage
from app.coach.stage_sizing import sizing_note, stage_label, stage_quote

STEP = re.compile(r"\b(C|P|AP|L|SL)\d\b|\bEL\b")


def test_labels():
    assert stage_label("CORE") == "Core stage"
    assert stage_label("ADVANCED_PROFESSIONAL") == "Advanced Professional stage"


def test_quotes_are_verbatim():
    assert stage_quote("CORE") == stage("CORE")["keyElements"][2]
    assert stage_quote("PROFESSIONAL") == "Begins to get work done through others - guiding, influencing, coaching"
    assert stage_quote("LEADERSHIP") == stage("LEADERSHIP")["keyQuestions"][0]
    assert stage_quote("ENTERPRISE_LEADERSHIP") is None


def test_notes_name_the_stage_never_a_step():
    for sid in ("CORE", "PROFESSIONAL", "ADVANCED_PROFESSIONAL", "LEADERSHIP", "SENIOR_LEADERSHIP"):
        for fam in ("data-engineering", "people-hr", "commercial-sales"):
            note = sizing_note(sid, fam)
            assert note and "-stage work" in note
            assert not STEP.search(note)
    assert sizing_note("ENTERPRISE_LEADERSHIP", "data-engineering") is None


def test_leadership_notes_say_what_the_family_templates_do_and_read_the_question_as_a_question():
    q = stage("LEADERSHIP")["keyQuestions"][0]
    assert sizing_note("CORE", "people-hr") == (
        f"It's sized for Core-stage work: Alaska's framework describes that stage as '{stage('CORE')['keyElements'][2]}', so this draft includes sharing what works with your team."
    )
    for fam in ("data-engineering", "people-hr", "commercial-sales"):
        assert sizing_note("LEADERSHIP", fam) == (
            f"It's sized for Leadership-stage work: Alaska's framework asks of that stage, '{q}', so the measure includes walking teammates through the pattern."
        )
