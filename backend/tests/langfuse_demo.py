"""Sends a scripted and a live-mode conversation to a LOCAL Langfuse, for `npm run telemetry:demo-langfuse`.

Synthetic persona, scripted replies, and the mocked model transport the tests use (httpx2.MockTransport):
no model key, no network beyond Langfuse on this machine. The spans go through the same allow-list as
everywhere else, so what arrives in Langfuse is metadata only. Run the local Langfuse first (backend/README.md).
"""

from __future__ import annotations

import os
import sys
import tempfile
import time

import httpx2

# The npm script supplies the local synthetic project keys from deploy/langfuse/docker-compose.yml.
os.environ.setdefault("LANGFUSE_HOST", "http://localhost:3000")
os.environ["TELEMETRY_EXPORTER"] = "otlp"
os.environ["TELEMETRY_ENVIRONMENT"] = "local"
os.environ["GOAL_COACH_SCRIPTED_DELAY"] = "0"

from fastapi.testclient import TestClient  # noqa: E402

from app.coach.live import coach as live  # noqa: E402
from app.llm import make_async_client  # noqa: E402
from app.settings import Settings  # noqa: E402
from app.web import create_app  # noqa: E402
from conftest import H  # noqa: E402
from test_live_coach import ENV, out, reply  # noqa: E402

DRAFT = {"description": "Strengthen how I calm guests during boarding.", "measure": "By 31 December 2027, three crewmembers give feedback.", "category": "Values & Leadership Principles", "initiatives": []}
FOLLOW = ("Clearer measure", "Narrow the scope", "Add a checkpoint", "Change the focus")
PERSONA = "noor"


def post(c, sid, event):
    r = c.post(f"/api/coach/sessions/{sid}/events", headers=H(PERSONA), json={"event": event, "pace": "reduced"})
    assert r.status_code == 200, r.status_code


def session(c) -> str:
    return c.post("/api/coach/sessions", headers=H(PERSONA)).json()["session"]["id"]


def scripted(tmp: str) -> int:
    os.environ["GOAL_COACH_MODE"] = "scripted"
    app = create_app(Settings(db_url=f"sqlite:///{tmp}/scripted.db", dist_dir=None, scripted_delay=False))
    with TestClient(app) as c:
        sid = session(c)
        events = [{"type": "start"}, {"type": "choose", "optionId": "project"}, {"type": "text", "text": "A synthetic project"}]
        for e in events:
            post(c, sid, e)
    return len(events)


def live_mode(tmp: str) -> int:
    os.environ["GOAL_COACH_MODE"] = "live"
    for k, v in ENV.items():
        os.environ[k] = v
    replies = [
        reply(out(message="Noted.")),
        reply(out(kind="answer_then_question", message="A measure is checkable.")),
        reply(out(kind="out_of_scope", scope="rating_or_evaluation", message="Outside what I help with.")),
        reply(out(labels=("Only", "B", "C"))),  # invalid output: one retry, then it is valid
        reply(out(step="workDetail")),
        httpx2.ConnectError("synthetic connection failure"),
        reply(out(), stop_reason="refusal", stop_details={"type": "refusal", "category": "cyber", "explanation": "synthetic"}),
        reply(out()),
        reply(out(kind="draft", step="draft", message="Here is a draft.", question="Adjust it?", labels=FOLLOW, draft=DRAFT)),
        httpx2.Response(500, json={"type": "error", "error": {"type": "api_error", "message": "synthetic"}}),
        httpx2.ReadTimeout("synthetic timeout"),
    ]

    def handler(request: httpx2.Request) -> httpx2.Response:
        time.sleep(0.15)  # a model call takes time, so latency is visible
        r = replies.pop(0)
        if isinstance(r, Exception):
            raise r
        return r

    client = make_async_client(ENV, http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(handler)), max_retries=0)
    live.make_async_client = lambda env, **_: client
    app = create_app(Settings(db_url=f"sqlite:///{tmp}/live.db", dist_dir=None, scripted_delay=False))
    turns = 0
    with TestClient(app) as c:
        sid = session(c)
        for e in [{"type": "start"}, {"type": "text", "text": "What makes a goal measurable?"}, {"type": "text", "text": "Rate my manager"}, {"type": "choose", "optionId": "o1"}, {"type": "text", "text": "In my own words"}, {"type": "choose", "optionId": "o2"}, {"type": "choose", "optionId": "o3"}, {"type": "choose", "optionId": "rhythm"}]:
            post(c, sid, e)
            turns += 1
        sid = session(c)
        for e in [{"type": "start"}, {"type": "choose", "optionId": "o1"}, {"type": "choose", "optionId": "o1"}, {"type": "choose", "optionId": "o2"}, {"type": "regenerate"}, {"type": "regenerate"}]:
            post(c, sid, e)
            turns += 1
    assert not replies, "every scripted model reply was used"
    return turns


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        n = scripted(tmp) + live_mode(tmp)
    print(f"sent {n} coach turns (scripted and live, mocked model) to {os.environ['LANGFUSE_HOST']}; spans are flushed")
    sys.exit(0)
