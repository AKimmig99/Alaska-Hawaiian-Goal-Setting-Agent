"""`npm run telemetry:verify-langfuse`: checks what actually arrived in a (local) Langfuse.

Reads recent observations from Langfuse's public API (v4 serves /api/public/v2/observations; the
trace is the observations that share a traceId) and FAILS if:
- any observation has a non-empty input or output (Langfuse's fields for prompts and completions);
- any metadata key or value is outside allowlist.yaml: every key must be `attributes.<allowed key>`
  with a valid value for that span, `resourceAttributes.<resource key>`, or `scope.name`; a status
  message, a forbidden key or any other key counts as a violation;
- model, tokens or latency are missing where they are expected: every successful gen_ai.chat needs
  a model, input and output tokens above zero, and a latency above zero; every coach.turn needs
  app.prompt_version;
- there is nothing to check (no coach.turn, or no gen_ai.chat).
Exit code 0 only if all of that holds. Settings: LANGFUSE_HOST and the keys, like the exporter.
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx

from . import allowlist, otlp

PAGE = 50
EMPTY = (None, "", {}, [], ())


def fetch(host: str, auth: tuple[str, str], since: datetime) -> list[dict]:
    rows: list[dict] = []
    cursor = None
    with httpx.Client(base_url=host, auth=auth, timeout=30) as client:
        while True:
            params: dict[str, Any] = {"limit": PAGE, "fromStartTime": since.strftime("%Y-%m-%dT%H:%M:%S.000Z"), "fields": "core,basic,usage,model,io,metadata"}
            if cursor:
                params["cursor"] = cursor
            r = client.get("/api/public/v2/observations", params=params)
            r.raise_for_status()
            body = r.json()
            rows += body["data"]
            cursor = (body.get("meta") or {}).get("cursor")
            if not cursor:
                return rows


def _value(v: Any) -> Any:
    return tuple(v) if isinstance(v, list) else v


def problems(rows: list[dict], allow: allowlist.AllowList) -> list[str]:
    """Every way the observations break the rules, each naming the trace, the observation and the rule, never a value."""
    found: list[str] = []
    chats = turns = 0
    for o in rows:
        where = f"trace {o.get('traceId')} observation {o.get('id')} ({o.get('name')})"
        for field in ("input", "output"):
            if o.get(field) not in EMPTY:
                found.append(f"{where}: non-empty {field}")
        if o.get("statusMessage") not in EMPTY:
            found.append(f"{where}: non-empty statusMessage")
        meta: Mapping[str, Any] = o.get("metadata") or {}
        attrs, resource = {}, {}
        for key, value in meta.items():
            if key.startswith("attributes."):
                attrs[key.removeprefix("attributes.")] = _value(value)
            elif key.startswith("resourceAttributes."):
                resource[key.removeprefix("resourceAttributes.")] = _value(value)
            elif key == "scope.name" and value == "goal_coach":
                pass
            else:
                found.append(f"{where}: metadata key outside the allow-list ({key})")
        if o.get("name") not in allow.spans:
            found.append(f"{where}: span name outside the allow-list")
            continue
        if (v := allow.span_violation(o["name"], attrs)) is not None:
            found.append(f"{where}: attributes break the allow-list ({v})")
        if (v := allow.resource_violation(resource)) is not None:
            found.append(f"{where}: resource breaks the allow-list ({v})")
        if o["name"] == "coach.turn":
            turns += 1
            if "app.prompt_version" not in attrs:
                found.append(f"{where}: app.prompt_version missing")
        else:
            chats += 1
            if "error.type" not in attrs:  # a successful model call
                usage = o.get("usageDetails") or {}
                if not o.get("model"):
                    found.append(f"{where}: model missing")
                if not (usage.get("input", 0) > 0 and usage.get("output", 0) > 0):
                    found.append(f"{where}: input or output tokens missing")
                if not (o.get("latency") or 0) > 0:
                    found.append(f"{where}: latency missing")
    if not turns:
        found.append("no coach.turn observation to check")
    if not chats:
        found.append("no gen_ai.chat observation to check")
    return found


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--since-minutes", type=int, default=120, help="only observations started in this window (default 120)")
    ap.add_argument("--wait", type=int, default=30, help="seconds to wait for observations to appear (default 30)")
    args = ap.parse_args(argv)
    try:
        cfg = otlp.config_from_env(os.environ)  # the same settings, validated the same way
        auth = (otlp._secret(os.environ, "LANGFUSE_PUBLIC_KEY"), otlp._secret(os.environ, "LANGFUSE_SECRET_KEY"))
    except allowlist.TelemetryConfigError as e:
        print(f"FAIL: {e}")
        return 2
    host = cfg.endpoint.removesuffix(otlp.TRACES_PATH)
    since = datetime.now(timezone.utc) - timedelta(minutes=args.since_minutes)
    allow = allowlist.load()
    deadline = time.time() + args.wait
    while True:
        try:
            rows = fetch(host, auth, since)
        except httpx.HTTPError as e:
            print(f"FAIL: could not read Langfuse ({type(e).__name__})")
            return 2
        names = {o.get("name") for o in rows}
        if {"coach.turn", "gen_ai.chat"} <= names or time.time() >= deadline:
            break
        time.sleep(3)
    found = problems(rows, allow)
    traces = {o["traceId"] for o in rows}
    n_turn = sum(o.get("name") == "coach.turn" for o in rows)
    n_chat = sum(o.get("name") == "gen_ai.chat" for o in rows)
    print(f"checked {len(rows)} observations in {len(traces)} traces ({n_turn} coach.turn, {n_chat} gen_ai.chat) from {host}")
    for line in found:
        print(f"FAIL: {line}")
    if found:
        print(f"FAILED: {len(found)} problem(s)")
        return 1
    print("OK: no input, output or metadata outside the allow-list; model, tokens and latency present on every successful model call")
    return 0


if __name__ == "__main__":
    sys.exit(main())
