"""Claude on Microsoft Foundry: the client, its settings, and a one-shot key check.

The app calls a model only with GOAL_COACH_MODE=live (the live coach, app/coach/live/); by default
the coach is scripted and nothing here runs. This module also backs two manual commands:

    npm run llm:ping        # python -m app.llm: one tiny synthetic prompt, to test the key
    npm run llm:eval        # python -m app.coach.live.eval: canned live-coach turns, pass/fail

Neither ever prints the key.

Settings. The official SDK's `AnthropicFoundry` reads its own variables, so they aren't copied:
- ANTHROPIC_FOUNDRY_API_KEY_FILE  path of the mounted Foundry key (preferred). ANTHROPIC_FOUNDRY_API_KEY, the
                              key itself, is for local development only (never commit it; `.env` is gitignored)
- ANTHROPIC_FOUNDRY_RESOURCE  the resource name (https://<resource>.services.ai.azure.com/anthropic/)
  or ANTHROPIC_FOUNDRY_BASE_URL, the full endpoint (one of the two, not both)
The app adds two:
- GOAL_COACH_LLM_DEPLOYMENT   the Foundry deployment name, sent as `model` (default claude-opus-5-5)
- GOAL_COACH_LLM_EFFORT       output_config.effort: low | medium | high | xhigh | max (default low,
                              for a conversational turn's latency)
- GOAL_COACH_LLM_TIMEOUT_S    seconds before a live-coach turn gives up and falls back (default 20;
                              two in a row hand over, so 40 s is the worst wait before that)
"""

from __future__ import annotations

import os
import sys
import time
from collections.abc import Mapping, MutableMapping
from dataclasses import dataclass
from pathlib import Path

from .secret_files import SecretConfigError, read_secret

import logging

import anthropic
import httpx2
from anthropic import AnthropicFoundry, AsyncAnthropicFoundry

# G-12: at DEBUG the SDK logs each request's options, prompt included, and ANTHROPIC_LOG=debug|info
# turns that on. Its loggers are pinned to WARNING, which carries no request content.
for _name in ("anthropic", "httpx2"):
    logging.getLogger(_name).setLevel(logging.WARNING)
# The SDK's own OpenTelemetry tracing and trace-header propagation are off, so no
# ANTHROPIC_OPEN_TELEMETRY_* variable can turn on its content capture (G-12). The app's telemetry is
# app/telemetry/, metadata only.
SDK_TRACING_OFF = {"traces": False, "propagation": False}

REPO = Path(__file__).resolve().parents[2]
DEFAULT_DEPLOYMENT = "claude-opus-5-5"
DEFAULT_EFFORT = "low"
# Per live-coach call. No retries, and two failed turns in a row hand over to the scripted coach,
# so the longest a person can wait before the handover is 2 x 20 s = 40 s.
DEFAULT_TIMEOUT_S = 20.0
EFFORTS = ("low", "medium", "high", "xhigh", "max")
ENV_PREFIXES = ("ANTHROPIC_FOUNDRY_", "GOAL_COACH_LLM_")  # read_env_file never sets GOAL_COACH_MODE

PING_PROMPT = "This is a connection test. Reply with the single word: pong"
PING_MAX_TOKENS = 2048  # room for adaptive thinking before the one-word answer


class LlmConfigError(RuntimeError):
    """A setting is missing or invalid. The message names the variable, never its value."""


@dataclass(frozen=True)
class LlmSettings:
    deployment: str
    effort: str
    timeout_s: float = DEFAULT_TIMEOUT_S


def load_settings(env: Mapping[str, str]) -> LlmSettings:
    """Checks what AnthropicFoundry needs up front, so a gap is one clear line, not a traceback."""
    try:
        key = read_secret(env, "ANTHROPIC_FOUNDRY_API_KEY")
    except SecretConfigError as e:
        raise LlmConfigError(str(e)) from None
    if not key:
        raise LlmConfigError("ANTHROPIC_FOUNDRY_API_KEY_FILE (or, locally, ANTHROPIC_FOUNDRY_API_KEY) is not set (the Foundry key).")
    resource = (env.get("ANTHROPIC_FOUNDRY_RESOURCE") or "").strip()
    base_url = (env.get("ANTHROPIC_FOUNDRY_BASE_URL") or "").strip()
    if bool(resource) == bool(base_url):
        raise LlmConfigError("Set exactly one of ANTHROPIC_FOUNDRY_RESOURCE (the resource name) or ANTHROPIC_FOUNDRY_BASE_URL (the full endpoint).")
    if base_url and not base_url.lower().startswith("https://"):
        raise LlmConfigError("ANTHROPIC_FOUNDRY_BASE_URL must be an https:// URL.")
    deployment = (env.get("GOAL_COACH_LLM_DEPLOYMENT") or "").strip() or DEFAULT_DEPLOYMENT
    effort = (env.get("GOAL_COACH_LLM_EFFORT") or "").strip().lower() or DEFAULT_EFFORT
    if effort not in EFFORTS:
        raise LlmConfigError(f"GOAL_COACH_LLM_EFFORT must be one of {', '.join(EFFORTS)}.")
    raw_timeout = (env.get("GOAL_COACH_LLM_TIMEOUT_S") or "").strip()
    try:
        timeout_s = float(raw_timeout) if raw_timeout else DEFAULT_TIMEOUT_S
    except ValueError:
        timeout_s = -1.0
    if not 1 <= timeout_s <= 300:
        raise LlmConfigError("GOAL_COACH_LLM_TIMEOUT_S must be a number of seconds between 1 and 300.")
    return LlmSettings(deployment, effort, timeout_s)


def _api_key(env: Mapping[str, str]) -> str:
    try:
        key = read_secret(env, "ANTHROPIC_FOUNDRY_API_KEY")
    except SecretConfigError as e:
        raise LlmConfigError(str(e)) from None
    if not key:
        raise LlmConfigError("ANTHROPIC_FOUNDRY_API_KEY_FILE (or, locally, ANTHROPIC_FOUNDRY_API_KEY) is not set (the Foundry key).")
    return key


def make_client(env: Mapping[str, str], http_client: httpx2.Client | None = None) -> AnthropicFoundry:
    """The Foundry client. Credentials and endpoint come from the ANTHROPIC_FOUNDRY_* variables."""
    resource = (env.get("ANTHROPIC_FOUNDRY_RESOURCE") or "").strip() or None
    base_url = (env.get("ANTHROPIC_FOUNDRY_BASE_URL") or "").strip() or None
    return AnthropicFoundry(
        api_key=_api_key(env), resource=resource, base_url=base_url, http_client=http_client, open_telemetry=SDK_TRACING_OFF
    )


def make_async_client(
    env: Mapping[str, str], http_client: httpx2.AsyncClient | None = None, *, timeout: float = DEFAULT_TIMEOUT_S, max_retries: int = 0
) -> AsyncAnthropicFoundry:
    """The async Foundry client, for the live coach (its routes are async). Timeout and retries are
    set here: copying a Foundry client with `with_options` more than once is refused by the SDK. No
    retries by default, so GOAL_COACH_LLM_TIMEOUT_S is the whole wait for a turn."""
    resource = (env.get("ANTHROPIC_FOUNDRY_RESOURCE") or "").strip() or None
    base_url = (env.get("ANTHROPIC_FOUNDRY_BASE_URL") or "").strip() or None
    return AsyncAnthropicFoundry(
        api_key=_api_key(env),
        resource=resource,
        base_url=base_url,
        http_client=http_client,
        timeout=timeout,
        max_retries=max_retries,
        open_telemetry=SDK_TRACING_OFF,
    )


@dataclass(frozen=True)
class PingResult:
    ok: bool
    summary: str  # one line, safe to print: no key, no endpoint secrets


def ping(client: AnthropicFoundry, settings: LlmSettings) -> PingResult:
    """One tiny synthetic request. Checks stop_reason before reading any content."""
    started = time.perf_counter()
    try:
        response = client.messages.create(
            model=settings.deployment,
            max_tokens=PING_MAX_TOKENS,
            thinking={"type": "adaptive"},
            output_config={"effort": settings.effort},
            messages=[{"role": "user", "content": PING_PROMPT}],
        )
    except anthropic.AuthenticationError:
        return PingResult(False, "401: the Foundry key was refused. Check ANTHROPIC_FOUNDRY_API_KEY.")
    except anthropic.PermissionDeniedError:
        return PingResult(False, "403: the key can't use this resource or deployment.")
    except anthropic.NotFoundError:
        return PingResult(False, f"404: no deployment '{settings.deployment}' at this endpoint. Check GOAL_COACH_LLM_DEPLOYMENT and the resource.")
    except anthropic.RateLimitError:
        return PingResult(False, "429: rate limited. Try again in a minute.")
    except anthropic.BadRequestError as e:
        return PingResult(False, f"400: the request was refused ({e.message}).")
    except anthropic.APIStatusError as e:
        return PingResult(False, f"{e.status_code}: the service returned an error.")
    except anthropic.APIConnectionError:
        return PingResult(False, "Couldn't reach the endpoint. Check ANTHROPIC_FOUNDRY_RESOURCE / ANTHROPIC_FOUNDRY_BASE_URL.")
    ms = (time.perf_counter() - started) * 1000
    usage = f"{response.usage.input_tokens} in / {response.usage.output_tokens} out tokens, {ms:.0f} ms"
    if response.stop_reason == "refusal":
        category = response.stop_details.category if response.stop_details else None
        return PingResult(False, f"The model declined (refusal, category {category}). {usage}")
    if response.stop_reason == "max_tokens":
        return PingResult(False, f"Stopped at max_tokens before answering. {usage}")
    text = " ".join(b.text for b in response.content if b.type == "text").strip()
    return PingResult(True, f"{response.model} replied {text!r} (stop_reason {response.stop_reason}, effort {settings.effort}). {usage}")


def read_env_file(path: Path, env: MutableMapping[str, str]) -> None:
    """Fills in this module's variables (and only those) from a KEY=VALUE file, without
    overriding anything already set. The rest of the app reads no .env file."""
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        key, sep, value = line.strip().partition("=")
        key = key.removeprefix("export ").strip()
        if not sep or not key.startswith(ENV_PREFIXES) or key in env:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        if value:
            env[key] = value


def main(env: MutableMapping[str, str] | None = None, env_file: Path = REPO / ".env", out=None) -> int:
    env = dict(os.environ) if env is None else env
    out = out or sys.stdout
    read_env_file(env_file, env)
    try:
        settings = load_settings(env)
        client = make_client(env)
    except (LlmConfigError, ValueError) as e:
        print(f"llm:ping FAIL {e}", file=out)
        return 1
    print(f"llm:ping deployment {settings.deployment}, effort {settings.effort}, one synthetic prompt", file=out)
    result = ping(client, settings)
    print(f"llm:ping {'OK' if result.ok else 'FAIL'} {result.summary}", file=out)
    return 0 if result.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
