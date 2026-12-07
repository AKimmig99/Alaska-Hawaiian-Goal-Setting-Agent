"""The invented org (read through the SuccessFactors connector, mock), team goals and theme tags."""

import json
import re

from app.coach.personas import get_persona
from app.coach.reference import PLAN_YEAR
from app.coach.role_profiles import role_profile
import sf_mock
from app.team.themes import GOAL_THEMES, THEME_IDS, THEMES, themes_for

cr = sf_mock.own


def team_for(manager):
    return sf_mock.directory(manager).team_for(manager)


def has_team(ref):
    return sf_mock.directory(ref).has_team(ref)


def member_in_chain(manager, ref):
    return sf_mock.directory(manager).member_in_chain(manager, ref)


def chain_members(manager):
    return sf_mock.directory(manager).chain_members(manager)

# The 32 synthetic people in the client's design-pack fixtures. Ours must not collide with them.
DESIGN_PACK_NAMES = {
    "Dana Whitfield", "Marcus Oyelaran", "Priya Raghavan", "Tomas Brennan", "Helen Osei", "Nadia Kowalski",
    "Ellis Fontaine", "Val Petrakis", "Jonah Reinhardt", "Amara Sow", "Greg Lindqvist", "Simone Achebe",
    "Ruth Caldeira", "Devon Ikeda", "Stefan Mwangi", "Lena Drummond", "Oscar Villanueva", "Ingrid Sollas",
    "Theo Baptiste", "Marta Kovac", "Idris Vanterpool", "Freya Lindholm", "Caleb Nwosu", "Rosa Delacruz",
    "Hamish Tulloch", "Yuki Tanabe", "Bernard Achterberg", "Solange Birkett", "Aleksei Novak",
    "Imani Fadahunsi", "Rafael Quiñones", "Astrid Lemaire",
}


def members(manager: str):
    return chain_members(manager)


def current(ref: str):
    return [g for g in cr.goals_for(ref) if g.plan_year == PLAN_YEAR]


LEADERS = ("ken", "leandro", "rafael")


def test_only_the_three_leaders_have_teams():
    assert all(has_team(m) for m in LEADERS)
    assert not any(has_team(p) for p in ("noor", "imani", "tamsin"))
    assert [len(members(m)) for m in LEADERS] == [13, 6, 6]


def test_each_individual_contributor_reports_to_their_leader_matching_their_role_cards():
    for person, leader in (("noor", "ken"), ("imani", "leandro"), ("tamsin", "rafael")):
        p, boss = get_persona(person), get_persona(leader)
        assert member_in_chain(leader, person)
        assert (p.manager.first_name, p.manager.last_name) == (boss.first_name, boss.last_name)
        assert member_in_chain(leader, leader) is None
        for other in LEADERS:
            if other != leader:
                assert member_in_chain(other, person) is None


def test_every_member_has_two_or_three_current_goals_and_a_valid_group():
    for manager in LEADERS:
        groups = {g.id for g in team_for(manager).groups}
        for m in members(manager):
            assert m.group_id in groups
            n = len(current(m.ref))
            assert 2 <= n <= 3, (m.ref, n)


def test_every_current_team_goal_has_one_to_three_known_themes_and_every_tag_points_at_a_real_goal():
    refs = set()
    for manager in LEADERS:
        for m in members(manager):
            for g in current(m.ref):
                refs.add(g.ref)
                assert 1 <= len(themes_for(g.ref)) <= 3, g.ref
                assert set(themes_for(g.ref)) <= set(THEME_IDS)
    every_ref = {g.ref for p in (*LEADERS, *[m.ref for mg in LEADERS for m in members(mg)]) for g in cr.goals_for(p)}
    assert set(GOAL_THEMES) <= every_ref
    assert refs <= set(GOAL_THEMES)


def test_names_are_unique_and_avoid_the_design_pack_people():
    names = [f"{m.first_name} {m.last_name}" for mg in LEADERS for m in members(mg)]
    names += [f"{get_persona(m).first_name} {get_persona(m).last_name}" for m in LEADERS]
    assert len(names) == len(set(names))
    assert not set(names) & DESIGN_PACK_NAMES


def test_personal_growth_never_reaches_health_or_wellbeing():
    health = re.compile(r"\b(health|wellbeing|well-being|medical|mental|stress|weight)", re.I)
    for t in THEMES:
        assert not health.search(f"{t.label} {t.description} {t.support}")
    for manager in LEADERS:
        for m in members(manager):
            for g in current(m.ref):
                if "personal-growth" in themes_for(g.ref):
                    assert not health.search(f"{g.description} {g.measure}"), g.ref


def test_the_hr_and_sales_teams_never_read_like_a_data_engineering_team():
    data_engineering = re.compile(r"\bSQL\b|pipelines?|data engineer|\bETL\b|data warehouse|streaming|on-call|runbook|\bPython\b", re.I)
    for manager in ("leandro", "rafael"):
        for g in [g for m in members(manager) for g in cr.goals_for(m.ref)] + cr.goals_for(manager):
            assert not data_engineering.search(json.dumps([g.description, g.measure])), g.ref
    # The sales team also respects its role family's own exclusions (no pay, quota-style or HR vocabulary).
    patterns = role_profile("commercial-sales").excluded_patterns
    for g in [g for m in members("rafael") for g in cr.goals_for(m.ref)] + cr.goals_for("rafael"):
        assert not any(p.search(json.dumps([g.description, g.measure])) for p in patterns), g.ref


def test_kens_team_is_where_ai_and_data_is_hot():
    def ai(manager):
        return [m for m in members(manager) if any("ai-data" in themes_for(g.ref) for g in current(m.ref))]

    assert len(ai("ken")) == 11
    assert len(ai("leandro")) == 2 and len(ai("rafael")) == 3


def test_leaders_have_their_own_goals_in_both_periods():
    for manager in LEADERS:
        years = {g.plan_year for g in cr.goals_for(manager)}
        assert years == {PLAN_YEAR, PLAN_YEAR - 1}
