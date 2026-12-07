"""The Langfuse verifier (npm run telemetry:verify-langfuse) must fail on exactly what it says it fails on.
Rows are shaped like the real /api/public/v2/observations responses of Langfuse v4.83.0."""

from __future__ import annotations

import copy

import pytest

from app.telemetry import allowlist
from app.telemetry.verify_langfuse import problems

RESOURCE = {"scope.name": "goal_coach", "resourceAttributes.service.name": "goal-coach", "resourceAttributes.service.version": "0.1.0", "resourceAttributes.deployment.environment": "local"}
TURN = {
    "id": "t1", "name": "coach.turn", "type": "SPAN", "input": None, "output": None, "statusMessage": "", "model": "", "usageDetails": {}, "latency": 0.2,
    "metadata": {**RESOURCE, "attributes.app.prompt_version": "a" * 64, "attributes.app.step": "draft", "attributes.app.duration_ms": 3, "attributes.app.handover": False},
}
CHAT = {
    "id": "c1", "name": "gen_ai.chat", "type": "GENERATION", "input": None, "output": None, "statusMessage": "", "model": "claude-opus-5-5", "usageDetails": {"input": 100, "output": 40, "total": 140}, "latency": 0.15,
    "metadata": {**RESOURCE, "attributes.gen_ai.request.model": "claude-opus-5-5", "attributes.gen_ai.response.finish_reasons": ["end_turn"], "attributes.gen_ai.usage.input_tokens": 100},
}
ALLOW = allowlist.load()


def with_(row, **change):
    row = copy.deepcopy(row)
    for k, v in change.items():
        if k.startswith("metadata."):
            row["metadata"][k.removeprefix("metadata.")] = v
        else:
            row[k] = v
    return row


def test_clean_observations_pass():
    assert problems([TURN, CHAT], ALLOW) == []


@pytest.mark.parametrize(
    ("bad", "words"),
    [
        (with_(CHAT, input="a goal I wrote"), "non-empty input"),
        (with_(CHAT, output=[{"role": "assistant"}]), "non-empty output"),
        (with_(TURN, statusMessage="boom"), "non-empty statusMessage"),
        (with_(TURN, **{"metadata.attributes.app.note": "free text"}), "break the allow-list"),
        (with_(TURN, **{"metadata.attributes.app.step": "my goal is to"}), "break the allow-list"),
        (with_(TURN, **{"metadata.attributes.input.value": "x"}), "break the allow-list"),
        (with_(TURN, **{"metadata.langfuse.observation.input": "x"}), "outside the allow-list (langfuse.observation.input)"),
        (with_(TURN, **{"metadata.resourceAttributes.service.name": "someone-else"}), "resource breaks"),
        (with_(TURN, **{"metadata.resourceAttributes.host.name": "laptop"}), "resource breaks"),
        (with_(TURN, name="coach.unknown"), "span name outside"),
        (with_(CHAT, model=""), "model missing"),
        (with_(CHAT, usageDetails={}), "tokens missing"),
        (with_(CHAT, usageDetails={"input": 100}), "tokens missing"),
        (with_(CHAT, latency=0), "latency missing"),
        (with_(CHAT, latency=None), "latency missing"),
    ],
)
def test_each_rule_is_enforced(bad, words):
    found = problems([bad, CHAT] if bad["name"] == "coach.turn" or bad["name"] == "coach.unknown" else [TURN, bad], ALLOW)
    assert any(words in f for f in found), found


def test_a_turn_without_prompt_version_fails():
    row = copy.deepcopy(TURN)
    del row["metadata"]["attributes.app.prompt_version"]
    assert any("prompt_version missing" in f for f in problems([row, CHAT], ALLOW))


def test_an_errored_model_call_needs_no_tokens_but_nothing_to_check_fails():
    errored = with_(CHAT, usageDetails={}, latency=0, **{"metadata.attributes.error.type": "APITimeoutError"})
    assert problems([TURN, errored], ALLOW) == []
    assert problems([], ALLOW) == ["no coach.turn observation to check", "no gen_ai.chat observation to check"]
    assert problems([TURN], ALLOW) == ["no gen_ai.chat observation to check"]


def test_problems_never_quote_a_value():
    found = problems([with_(CHAT, input="CANARYgoal text", **{"metadata.attributes.app.step": "CANARYstep text"})], ALLOW)
    assert found and not any("CANARY" in f for f in found)


def test_a_problem_names_the_trace_and_the_observation():
    bad = with_(CHAT, input="a goal I wrote", id="obs-bad", traceId="trace-bad")
    found = problems([with_(TURN, traceId="trace-ok"), bad], ALLOW)
    assert found == ["trace trace-bad observation obs-bad (gen_ai.chat): non-empty input"]
