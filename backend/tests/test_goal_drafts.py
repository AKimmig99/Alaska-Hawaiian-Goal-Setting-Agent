import re

from app.coach.goal_drafts import FREE_TEXT_MAX, CoachAnswers, compose_draft, normalize_free_text
from app.coach.personas import PERSONAS, Persona
from app.coach.reference import CATEGORY_VALUES, INITIATIVES
from conftest import all_answer_paths, persona

STEP_PATTERN = re.compile(r"\b(C|P|AP|L|SL)\d\b|\bEL\b")


def check_draft(d, p: Persona, label: str) -> None:
    assert len(d.description) <= 500, label
    assert len(d.measure) <= 1000, label
    assert d.category in CATEGORY_VALUES, label
    assert d.initiatives and all(i in INITIATIVES for i in d.initiatives), label
    assert len(set(d.initiatives)) == len(d.initiatives), label
    text = f"{d.description} {d.measure} {d.sizing_note or ''}"
    assert not re.search(r"[{}]", text), label
    assert "  " not in text and ".." not in text, label
    assert not re.search(r"undefined|None|null", text), label
    assert p.career_step not in text, label
    assert not STEP_PATTERN.search(text), label
    assert d.status == "Not Started"
    assert d.generated_by == "scripted_stub"


def test_every_scripted_path_yields_a_draft_career_runway_will_accept():
    count = 0
    for p in PERSONAS:
        for answers in all_answer_paths(p):
            for v in range(2):
                check_draft(compose_draft(p, answers, v), p, f"{p.id} {answers} v{v}")
                count += 1
    assert count > 1000


def test_longest_free_text_stays_inside_the_limits():
    longest = ("I want to get much better at this particular part of my work " * 3)[:FREE_TEXT_MAX]
    for p in PERSONAS:
        t = normalize_free_text(longest)
        answers = CoachAnswers(work_type="project", work_text=t, focus="interpersonal", focus_text=t, measure_text=t)
        for v in range(2):
            check_draft(compose_draft(p, answers, v), p, f"{p.id} free text")


def test_free_text_keeps_the_persons_words_and_case():
    assert normalize_free_text("  Calming nervous flyers!  ") == "Calming nervous flyers"
    assert normalize_free_text("SEA turns.") == "SEA turns"
    assert normalize_free_text("Seattle   regulars...") == "Seattle regulars"
    assert normalize_free_text("...") == ""


HR_DEFAULT = CoachAnswers(work_type="run", work_ids=("er-process", "coaching", "analytics"), focus="interpersonal", focus_id="hard-conversations", measure_id="survey-pulse")
SALES_DEFAULT = CoachAnswers(work_type="run", work_ids=("renewals", "proposals", "crm"), focus="operational", focus_id="proposal-speed", measure_id="proposal-turnaround")
DE_DEFAULT = CoachAnswers(work_type="project", work_ids=("streaming",), focus="technical", focus_id="dq", measure_id="incident-reports")


def test_manager_default_path_uses_the_teams_templates_with_a_true_leadership_note():
    d = compose_draft(persona("leandro"), HR_DEFAULT, 0)
    assert d.sizing_note == (
        "It's sized for Leadership-stage work: Alaska's framework asks of that stage, "
        "'Does the role supervise or direct the work of others?', so the measure includes walking teammates through the pattern."
    )
    assert "walk two teammates through the summary format" in d.measure
    assert compose_draft(persona("ken"), DE_DEFAULT, 0).sizing_note == d.sizing_note


def test_hr_business_partner_default_path_matches_the_scripted_draft():
    d = compose_draft(persona("imani"), HR_DEFAULT, 0)
    assert d.description == (
        'Make my partnering across the three ways I keep our people processes running (employee relations process and guidance, manager coaching and people analytics requests) easier for managers and business leaders to use, with a focus on coaching managers through hard conversations, so people decisions are made sooner and with fewer surprises.'
    )
    assert d.measure == (
        'By 30 June 2027, use a one-page summary of options and trade-offs for every significant people question I advise on, and ask Leandro for feedback on two of them. By 31 December 2027, managers I partner with report in a short pulse survey that the actions agreed from engagement-survey themes are under way, up from the Q1 baseline, and I walk two teammates through the summary format so the HR team uses it too. Progress is tracked through a short pulse survey of the managers I partner with.'
    )
    assert d.category == 'Values & Leadership Principles'
    assert d.initiatives == ('Invest in our People and Culture',)
    assert d.sizing_note == (
        "It's sized for Professional-stage work: Alaska's framework describes that stage as 'Begins to get work done through others - guiding, influencing, coaching', so the measure includes walking teammates through the pattern."
    )


def test_cargo_account_manager_default_path_matches_the_scripted_draft():
    d = compose_draft(persona("tamsin"), SALES_DEFAULT, 0)
    assert d.description == (
        'Work toward faster proposal turnaround across the three ways I keep my accounts healthy (rate and contract renewals, proposal turnaround and CRM hygiene) by finding and fixing the biggest recurring causes, so customers and our operations partners can plan around dependable capacity and rates.'
    )
    assert d.measure == (
        'By 31 March 2027, baseline the current picture and agree priorities with Rafael. By 31 December 2027, at least 90% of rate proposals in my accounts go out within the agreed turnaround time, up from the Q1 baseline, and I walk two teammates through the fixes so they hold. Progress is tracked through proposal turnaround reports.'
    )
    assert d.category == 'Business / Strategic Priorities'
    assert d.initiatives == ('Generate Durable Financial Performance', 'Be Best in Class Operators')
    assert d.sizing_note == (
        "It's sized for Professional-stage work: Alaska's framework describes that stage as 'Begins to get work done through others - guiding, influencing, coaching', so the measure includes walking teammates through the pattern."
    )


def test_data_engineer_default_path_matches_the_scripted_draft():
    d = compose_draft(persona("noor"), DE_DEFAULT, 0)
    assert d.description == (
        "Develop hands-on depth in data quality and observability by applying it to our migration of batch pipelines to streaming, so the teams that rely on our data can trust it without checking it by hand."
    )
    assert d.measure == (
        "By 30 June 2027, complete a structured learning path in data quality and observability and agree the pipelines in scope with Ken. By 30 September 2027, data incidents in scope that are found by downstream users, rather than by our own monitoring, fall by half against the Q1 baseline. By 31 December 2027, document the pattern in a short runbook and walk two teammates through it so it outlives my involvement. Progress is tracked through pipeline monitoring and incident reports."
    )
    assert d.category == "Skills Development"
    assert d.initiatives == ("Be Best in Class Operators",)
    assert d.sizing_note == (
        "It's sized for Professional-stage work: Alaska's framework describes that stage as 'Begins to get work done through others - guiding, influencing, coaching', so the measure includes walking teammates through the pattern."
    )


def test_compute_cost_adds_the_financial_initiative():
    d = compose_draft(persona("noor"), DE_DEFAULT.with_(measure_id="compute-cost"), 0)
    assert d.initiatives == ("Generate Durable Financial Performance", "Be Best in Class Operators")


def test_variants_differ_and_wrap():
    p = persona("imani")
    a, b = compose_draft(p, HR_DEFAULT, 0), compose_draft(p, HR_DEFAULT, 1)
    assert a.description != b.description
    assert compose_draft(p, HR_DEFAULT, 2).description == a.description
    assert b.variant_count == 2
