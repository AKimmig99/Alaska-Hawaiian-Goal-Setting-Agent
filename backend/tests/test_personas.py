"""personas.yaml: it loads, a broken edit fails startup naming the file, the persona id and the
key, and a persona added to the file works through get_persona() and a live-coach turn."""

from __future__ import annotations

import pytest
import yaml

from app.coach.personas import DEFAULT_PERSONA_ID, PERSONAS, PERSONAS_PATH, PersonasError, get_persona, load
from app.coach.state_machine import CoachEvent

from conftest import HR_PATH, SALES_PATH, run
from test_live_coach import Rig, assert_whole_turn, out, reply
from app.coach.live.state import create_live_session


def _data() -> dict:
    return yaml.safe_load(PERSONAS_PATH.read_text(encoding="utf-8"))


def _write(tmp_path, data) -> object:
    path = tmp_path / "personas.yaml"
    path.write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True), encoding="utf-8")
    return path


def _fails(tmp_path, edit) -> str:
    data = _data()
    edit(data)
    with pytest.raises(PersonasError) as e:
        load(_write(tmp_path, data))
    return str(e.value)


def test_the_shipped_file_loads_the_six_demo_people_and_opens_as_noor():
    assert load() == PERSONAS
    assert [p.id for p in PERSONAS] == ["noor", "ken", "imani", "leandro", "tamsin", "rafael"]
    assert DEFAULT_PERSONA_ID == "noor"
    noor = get_persona("noor")
    assert (noor.career_step, noor.career_stage, noor.role_family, noor.illustrative_note) == ("P2", "PROFESSIONAL", "data-engineering", None)
    assert (noor.manager.first_name, noor.manager.last_name, noor.manager.title) == ("Ken", "Adeyemi", "Manager, Data Engineering")
    assert noor.sf_user_id == "noor" and get_persona("nobody") is None


def test_a_duplicate_id_fails_naming_it(tmp_path):
    msg = _fails(tmp_path, lambda d: d["personas"][1].update(id="noor"))
    assert msg.startswith("personas.yaml is not valid:") and "persona 'noor', id: duplicate id" in msg


def test_an_unknown_manager_fails_naming_the_persona_and_key(tmp_path):
    msg = _fails(tmp_path, lambda d: d["personas"][0]["manager"].update(persona="zed"))
    assert "persona 'noor', manager.persona: 'zed' is not a persona id" in msg


def test_a_manager_who_does_not_match_their_persona_fails(tmp_path):
    msg = _fails(tmp_path, lambda d: d["personas"][0]["manager"].update(last_name="Other"))
    assert "persona 'noor', manager: says Ken Other" in msg and "persona 'ken' is Ken Adeyemi" in msg


def test_a_bad_stage_fails_listing_the_stages(tmp_path):
    msg = _fails(tmp_path, lambda d: d["personas"][2].update(career_stage="CORE2"))
    assert "persona 'imani', career_stage: 'CORE2' is not a stage" in msg and "LEADERSHIP" in msg


def test_an_unknown_role_family_fails_pointing_at_the_readme(tmp_path):
    msg = _fails(tmp_path, lambda d: d["personas"][3].update(role_family="pilots"))
    assert "persona 'leandro', role_family: 'pilots' has no role_profiles entry" in msg
    assert "use one of ['data-engineering', 'people-hr', 'commercial-sales']" in msg


@pytest.mark.parametrize("key", ["last_name", "role_title", "role_family", "career_stage", "illustrative_note", "manager"])
def test_a_missing_required_field_fails_naming_it(tmp_path, key):
    msg = _fails(tmp_path, lambda d: d["personas"][0].pop(key))
    assert f"persona 'noor', {key}: Field required" in msg


def test_a_misspelled_key_and_a_duplicate_yaml_key_fail(tmp_path):
    assert "persona 'noor', role_titel: Extra inputs are not permitted" in _fails(tmp_path, lambda d: d["personas"][0].update(role_titel="x"))
    path = tmp_path / "personas.yaml"
    path.write_text(PERSONAS_PATH.read_text(encoding="utf-8").replace("version: 1\n", "version: 1\nversion: 1\n", 1), encoding="utf-8")
    with pytest.raises(PersonasError, match="duplicate key 'version'"):
        load(path)


def _with_priya(tmp_path):
    def add(d):
        d["personas"].append(
            dict(
                id="priya", first_name="Priya", last_name="Raman", initials="PR", role_title="HR Business Partner", role_family="people-hr",
                career_step="P1", career_stage="PROFESSIONAL", division="People", team="HR business partnering", base="Portland (PDX)",
                manager=dict(persona="leandro", first_name="Leandro", last_name="Voss", title="Manager, HR Business Partnering"),
                illustrative_note="Illustrative role content: not Talent-approved.",
            )
        )

    data = _data()
    add(data)
    return load(_write(tmp_path, data))


def test_a_new_persona_works_through_get_persona_and_one_live_coach_turn(tmp_path, monkeypatch):
    added = _with_priya(tmp_path)
    assert [p.id for p in added][-1] == "priya" and len(added) == 7
    monkeypatch.setattr("app.coach.personas.PERSONAS", added)
    p = get_persona("priya")
    assert (p.first_name, p.role_family, p.career_stage, p.manager.first_name) == ("Priya", "people-hr", "PROFESSIONAL", "Leandro")

    rig = Rig(reply(out(message="Hi Priya. Five quick questions, then one draft.")))
    s = rig.step(create_live_session(p), CoachEvent("start"))
    assert_whole_turn(s)
    turn = rig.turn()
    assert turn["person"]["first_name"] == "Priya" and turn["person"]["team"] == "HR business partnering"
    assert turn["person"]["manager_first_name"] == "Leandro" and turn["person"]["career_stage"] == "Professional"


ILLUSTRATIVE = "Illustrative role content: not Talent-approved."
NEW_PERSONAS = {"imani": ("people-hr", HR_PATH), "leandro": ("people-hr", HR_PATH), "tamsin": ("commercial-sales", SALES_PATH), "rafael": ("commercial-sales", SALES_PATH)}


@pytest.mark.parametrize("pid", sorted(NEW_PERSONAS))
def test_each_back_office_persona_works_through_get_persona_a_scripted_conversation_and_one_live_turn(pid):
    family, path = NEW_PERSONAS[pid]
    p = get_persona(pid)
    assert p is not None and p.role_family == family and p.sf_user_id == pid
    assert p.illustrative_note.startswith(ILLUSTRATIVE)  # labelled illustrative on the role card

    end = run(path, pid)[-1]  # the scripted conversation, start to draft
    assert end.step == "draft" and end.proposal is not None and end.proposal.generated_by == "scripted_stub"
    assert p.manager.first_name in end.proposal.measure

    rig = Rig(reply(out(message=f"Hi {p.first_name}. Five quick questions, then one draft.")))
    s = rig.step(create_live_session(p), CoachEvent("start"))  # one live turn against the mocked model
    assert_whole_turn(s)
    turn = rig.turn()
    assert turn["person"]["first_name"] == p.first_name and turn["person"]["manager_first_name"] == p.manager.first_name


def test_every_illustrative_family_persona_says_so_and_the_others_do_not():
    for p in PERSONAS:
        if p.role_family in ("people-hr", "commercial-sales"):
            assert p.illustrative_note and p.illustrative_note.startswith(ILLUSTRATIVE), p.id
        else:
            assert not (p.illustrative_note or "").startswith(ILLUSTRATIVE), p.id


def test_the_default_persona_is_pinned_not_the_first_in_the_file(tmp_path):
    data = _data()
    data["personas"].reverse()
    reordered = load(_write(tmp_path, data))
    assert reordered[0].id == "rafael" and DEFAULT_PERSONA_ID == "noor"


def test_deleting_the_default_persona_fails_startup_naming_it(tmp_path):
    msg = _fails(tmp_path, lambda d: d["personas"].pop(0))
    assert "default persona 'noor' is not in the file" in msg
