"""agent_config.yaml: it is checked at startup, a broken edit fails naming the key, and the coach's
API shapes in it match what the API takes and returns."""

from __future__ import annotations

import pytest
import yaml
from pydantic import ValidationError

from app.api.schemas import RESPONSE_MODELS, EventRequest, proposal_json
from app.coach.agent_config import CONFIG, CONFIG_PATH, AgentConfigError, load
from app.coach.goal_drafts import compose_draft
from app.coach.personas import PERSONAS

from conftest import H, all_answer_paths


def _edited(tmp_path, edit) -> str:
    data = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8"))
    edit(data)
    path = tmp_path / "agent_config.yaml"
    path.write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True), encoding="utf-8")
    with pytest.raises(AgentConfigError) as e:
        load(path)
    return str(e.value)


def test_the_shipped_file_loads():
    assert load() == CONFIG


def test_a_missing_key_fails_naming_it(tmp_path):
    msg = _edited(tmp_path, lambda d: d["goal_coach"]["messages"].pop("wrapped"))
    assert "goal_coach.messages.wrapped: Field required" in msg


def test_an_unknown_placeholder_fails_naming_the_ones_allowed(tmp_path):
    def edit(d):
        d["goal_coach"]["messages"]["measure"] = "How would {boss} know?"

    msg = _edited(tmp_path, edit)
    assert "goal_coach.messages.measure" in msg and "unknown placeholder {boss}" in msg and "{manager}" in msg


def test_a_gap_across_sections_fails(tmp_path):
    msg = _edited(tmp_path, lambda d: d["goal_templates"]["people-hr"].pop("technical"))
    assert "goal_templates.people-hr: missing ['technical']" in msg
    msg = _edited(tmp_path, lambda d: d["reflection"]["next_steps"]["data-engineering"].pop("narrow"))
    assert "reflection.next_steps.data-engineering: missing ['narrow']" in msg


def test_step_and_command_names_are_fixed_by_the_state_machines(tmp_path):
    assert "steps must be exactly" in _edited(tmp_path, lambda d: d["goal_coach"]["steps"].remove("measure"))
    assert "events must be exactly" in _edited(tmp_path, lambda d: d["io"]["events"].pop("restart"))


def test_a_duplicate_key_fails(tmp_path):
    path = tmp_path / "agent_config.yaml"
    path.write_text(CONFIG_PATH.read_text(encoding="utf-8").replace("version: 1\n", "version: 1\nversion: 1\n", 1), encoding="utf-8")
    with pytest.raises(AgentConfigError, match="duplicate key 'version'"):
        load(path)


def test_request_limits_come_from_the_file():
    limit = CONFIG.io.events["choose"]["optionId"]["max_length"]
    EventRequest.model_validate({"event": {"type": "choose", "optionId": "x" * limit}})
    with pytest.raises(ValidationError):
        EventRequest.model_validate({"event": {"type": "choose", "optionId": "x" * (limit + 1)}})


def test_every_scripted_draft_matches_the_proposal_shape():
    proposal = RESPONSE_MODELS["Proposal"]
    for p in PERSONAS:
        for a in all_answer_paths(p):
            for v in range(2):
                proposal.model_validate(proposal_json(compose_draft(p, a, v), "Connects to: x"))


def test_coach_responses_over_the_api_match_the_response_shapes(client):
    created, event, observed = RESPONSE_MODELS["CreateSessionResponse"], RESPONSE_MODELS["EventResponse"], RESPONSE_MODELS["ObservationsResponse"]

    def post(sid, h, body):
        r = client.post(f"/api/coach/sessions/{sid}/events", headers=h, json={"event": body})
        assert r.status_code == 200
        return event.model_validate(r.json()).session

    for p in PERSONAS:
        h = H(p.id)
        r = client.post("/api/coach/sessions", headers=h)
        s = created.model_validate(r.json()).session
        s = post(s.id, h, {"type": "start"})
        s = post(s.id, h, {"type": "choose", "optionId": "run"})
        s = post(s.id, h, {"type": "chooseMany", "optionIds": [o.id for o in s.prompt.options[:2]]})
        s = post(s.id, h, {"type": "choose", "optionId": "technical"})
        s = post(s.id, h, {"type": "text", "text": "my own words"})
        s = post(s.id, h, {"type": "choose", "optionId": s.prompt.options[0].id})
        assert s.proposal is not None
        for body in [{"type": "regenerate"}, {"type": "revise"}, {"type": "restart"}]:
            post(s.id, h, body)

        for t in client.get("/api/career-runway/patterns", headers=h).json()["threads"]:
            s = created.model_validate(client.post("/api/coach/sessions", headers=h, json={"reflectOn": t["id"]}).json()).session
            s = post(s.id, h, {"type": "start"})
            while s.prompt is not None:
                s = post(s.id, h, {"type": "choose", "optionId": s.prompt.options[0].id})
            assert s.reflection is not None

        r = client.post("/api/observations", headers=h, json={"description": "Develop x", "measure": "", "dueDate": "", "category": None, "initiatives": []})
        observed.model_validate(r.json())
