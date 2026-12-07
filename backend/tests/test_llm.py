"""The Foundry client and llm:ping, over a mocked HTTP layer: no live calls, ever."""

from __future__ import annotations

import io
import json

import httpx2
import pytest

from app import llm

ENV = {"ANTHROPIC_FOUNDRY_API_KEY": "test-key-not-real", "ANTHROPIC_FOUNDRY_RESOURCE": "example-resource"}


def _message(stop_reason="end_turn", content=None, stop_details=None) -> dict:
    return {
        "id": "msg_test",
        "type": "message",
        "role": "assistant",
        "model": "claude-opus-5-5",
        "content": content if content is not None else [{"type": "thinking", "thinking": "", "signature": "sig"}, {"type": "text", "text": "pong"}],
        "stop_reason": stop_reason,
        "stop_sequence": None,
        "stop_details": stop_details,
        "usage": {"input_tokens": 12, "output_tokens": 5},
    }


def _client(env, status=200, body=None):
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(status, json=body if body is not None else _message())

    client = llm.make_client(env, http_client=httpx2.Client(transport=httpx2.MockTransport(handler)))
    return client.with_options(max_retries=0), seen


def test_settings_default_to_opus_5_5_at_medium_effort():
    s = llm.load_settings(ENV)
    assert (s.deployment, s.effort, s.timeout_s) == ("claude-opus-5-5", "low", 20.0)
    s = llm.load_settings(ENV | {"GOAL_COACH_LLM_DEPLOYMENT": "my-claude", "GOAL_COACH_LLM_EFFORT": "HIGH"})
    assert (s.deployment, s.effort) == ("my-claude", "high")


@pytest.mark.parametrize(
    ("env", "names"),
    [
        ({"ANTHROPIC_FOUNDRY_RESOURCE": "r"}, "ANTHROPIC_FOUNDRY_API_KEY"),
        ({"ANTHROPIC_FOUNDRY_API_KEY": "k"}, "ANTHROPIC_FOUNDRY_RESOURCE"),
        (ENV | {"ANTHROPIC_FOUNDRY_BASE_URL": "https://x.example/anthropic/"}, "exactly one"),
        ({"ANTHROPIC_FOUNDRY_API_KEY": "k", "ANTHROPIC_FOUNDRY_BASE_URL": "http://x.example"}, "https"),
        (ENV | {"GOAL_COACH_LLM_EFFORT": "extreme"}, "GOAL_COACH_LLM_EFFORT"),
    ],
)
def test_a_missing_or_bad_setting_names_the_variable_never_the_key(env, names):
    with pytest.raises(llm.LlmConfigError) as e:
        llm.load_settings(env)
    assert names in str(e.value) and "test-key-not-real" not in str(e.value)


def test_ping_sends_a_claude_shaped_request_to_the_deployment():
    client, seen = _client(ENV)
    result = llm.ping(client, llm.load_settings(ENV | {"GOAL_COACH_LLM_DEPLOYMENT": "my-claude", "GOAL_COACH_LLM_EFFORT": "low"}))
    assert result.ok and "'pong'" in result.summary
    (req,) = seen
    assert req.url.host == "example-resource.services.ai.azure.com" and req.url.path == "/anthropic/v1/messages"
    body = json.loads(req.content)
    assert body["model"] == "my-claude" and body["max_tokens"] == llm.PING_MAX_TOKENS
    assert body["thinking"] == {"type": "adaptive"} and body["output_config"] == {"effort": "low"}
    assert [m["role"] for m in body["messages"]] == ["user"]  # no system role in messages, no prefill
    assert not {"temperature", "top_p", "top_k", "response_format"} & set(body)
    assert req.headers["x-api-key"] == "test-key-not-real"


def test_refusal_and_max_tokens_are_reported_before_any_content_is_read():
    client, _ = _client(ENV, body=_message("refusal", content=[], stop_details={"type": "refusal", "category": "cyber", "explanation": None}))
    r = llm.ping(client, llm.load_settings(ENV))
    assert not r.ok and "refusal" in r.summary and "cyber" in r.summary
    client, _ = _client(ENV, body=_message("max_tokens", content=[{"type": "thinking", "thinking": "", "signature": "s"}]))
    r = llm.ping(client, llm.load_settings(ENV))
    assert not r.ok and "max_tokens" in r.summary


@pytest.mark.parametrize(("status", "words"), [(401, "key was refused"), (404, "no deployment"), (429, "rate limited"), (500, "service returned an error")])
def test_http_errors_become_one_line_without_the_key(status, words):
    client, _ = _client(ENV, status=status, body={"type": "error", "error": {"type": "x", "message": "boom"}})
    r = llm.ping(client, llm.load_settings(ENV))
    assert not r.ok and words in r.summary and "test-key-not-real" not in r.summary


def test_main_reads_only_its_own_variables_from_the_env_file(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.write_text("SF_MODE=live\nexport ANTHROPIC_FOUNDRY_API_KEY='file-key'\nANTHROPIC_FOUNDRY_RESOURCE=file-res\nGOAL_COACH_LLM_EFFORT=\n", encoding="utf-8")
    env: dict[str, str] = {"ANTHROPIC_FOUNDRY_RESOURCE": "shell-res"}
    llm.read_env_file(env_file, env)
    assert env == {"ANTHROPIC_FOUNDRY_RESOURCE": "shell-res", "ANTHROPIC_FOUNDRY_API_KEY": "file-key"}

    sent: list[httpx2.Request] = []
    real = llm.make_client

    def mocked(e, http_client=None):
        return real(e, http_client=httpx2.Client(transport=httpx2.MockTransport(lambda r: (sent.append(r), httpx2.Response(200, json=_message()))[1])))

    monkeypatch.setattr(llm, "make_client", mocked)
    out = io.StringIO()
    assert llm.main(env={}, env_file=env_file, out=out) == 0
    assert "llm:ping OK" in out.getvalue() and "file-key" not in out.getvalue()
    assert sent[0].url.host == "file-res.services.ai.azure.com"


def test_main_without_a_key_fails_cleanly(tmp_path):
    out = io.StringIO()
    assert llm.main(env={}, env_file=tmp_path / "missing.env", out=out) == 1
    assert "ANTHROPIC_FOUNDRY_API_KEY" in out.getvalue()


def test_only_the_live_coach_imports_the_model_client():
    """The SDK is imported by app/llm.py and app/coach/live/ only, and web.py loads the live coach
    only inside the GOAL_COACH_MODE=live branch, so scripted mode never imports it."""
    import ast
    from pathlib import Path

    app_dir = Path(llm.__file__).parent
    live_dir = app_dir / "coach" / "live"
    for path in app_dir.rglob("*.py"):
        if path.name == "llm.py" or live_dir in path.parents:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module or ""] if isinstance(node, ast.ImportFrom) else []
            assert not [n for n in names if n.startswith("anthropic") or n.endswith("llm")], path
        top_level = [n for n in tree.body if isinstance(n, ast.ImportFrom)]
        assert not [n for n in top_level if (n.module or "").endswith("live.coach")], f"{path} imports the live coach at module level"
