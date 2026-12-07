"""Sends ONE deliberately bad trace to a LOCAL Langfuse, to prove `telemetry:verify-langfuse` fails on it.

Bypasses the app and its allow-list on purpose, straight to Langfuse's public OTLP ingestion
(v4 takes traces only there): the root `coach.turn` observation carries an input, its child
`gen_ai.chat` observation carries a metadata key that is not on the allow-list. Synthetic text only.
Never run it against anything but the throwaway local Langfuse; see backend/README.md.
"""

from __future__ import annotations

import base64
import os
import sys
import time

import httpx

TRACE, ROOT, CHILD = "ba0000000000000000000000000d0001", "ba0000000000d001", "ba0000000000d002"
host = os.environ.get("LANGFUSE_HOST", "http://localhost:3000")
if host.split("//")[1].split(":")[0] not in ("localhost", "127.0.0.1"):
    sys.exit("refusing: this only talks to a local Langfuse")
auth = base64.b64encode(f"{os.environ['LANGFUSE_PUBLIC_KEY']}:{os.environ['LANGFUSE_SECRET_KEY']}".encode()).decode()


def attr(key, value):
    return {"key": key, "value": {"stringValue": value}}


now = time.time_ns()
span = lambda sid, parent, name, attrs: {"traceId": TRACE, "spanId": sid, **({"parentSpanId": parent} if parent else {}), "name": name, "kind": 1, "startTimeUnixNano": str(now), "endTimeUnixNano": str(now + 150_000_000), "attributes": attrs}
body = {"resourceSpans": [{
    "resource": {"attributes": [attr("service.name", "goal-coach"), attr("service.version", "0.1.0"), attr("deployment.environment", "local")]},
    "scopeSpans": [{"scope": {"name": "goal_coach"}, "spans": [
        span(ROOT, None, "coach.turn", [attr("langfuse.observation.input", "SYNTHETIC input: pretend this is a goal")]),
        span(CHILD, ROOT, "gen_ai.chat", [attr("app.synthetic_note", "SYNTHETIC metadata key off the allow-list")]),
    ]}],
}]}
r = httpx.post(f"{host}/api/public/otel/v1/traces", json=body, headers={"Authorization": f"Basic {auth}", "x-langfuse-ingestion-version": "4"}, timeout=30)
print(f"sent bad trace {TRACE} (observations {ROOT} with input, {CHILD} with an unlisted metadata key): HTTP {r.status_code}")
sys.exit(0 if r.is_success else 1)
