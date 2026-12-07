"""The canary test, extended to sign-in: no token, code, verifier, state, nonce, client assertion, session id or claim reaches a
log, a span, stdout, stderr or an audit row. Detection is proven with negative controls (a planted value, and the
callback's query string without its redaction filter), so a passing test means the streams were really watched."""

from __future__ import annotations

import asyncio
import json
import logging
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi.testclient import TestClient
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from app import telemetry
from app.settings import Settings
from app.signin import CSRF_HEADER, LOGIN_COOKIE, SESSION_COOKIE, load_signin
from app.web import create_app
from test_signin import ENV, SAFE_ORIGIN, browser
from test_telemetry import _Transport

C_EMAIL = "CANARYemail-claim-8c21@example.invalid"
C_NAME = "CANARY Display-Name 4f7a"
C_EXTRA = "CANARYextra-claim-19ce"
C_UID = "CANARYuid.6b3d"  # the user-id claim itself: a PeopleSoft id is a person's identifier


def streams(spans, caplog, captured, audit_rows) -> dict[str, str]:
    formatter = logging.Formatter("%(name)s %(levelname)s %(message)s")
    return {
        "spans": "\n".join(s.to_json() for s in spans.get_finished_spans()),
        "logs": "\n".join(formatter.format(r) for r in caplog.records),
        "stdout": captured.out,
        "stderr": captured.err,
        "audit": json.dumps(audit_rows),
    }


async def get_via_uvicorn(app, path: str, cookie: str) -> bytes:
    """One GET through uvicorn's own HTTP protocol (its access log runs), carrying a cookie."""
    from uvicorn.config import Config
    from uvicorn.protocols.http.h11_impl import H11Protocol
    from uvicorn.server import ServerState

    config = Config(app=app, lifespan="off", log_config=None, access_log=True)
    config.load()
    protocol = H11Protocol(config=config, server_state=ServerState(), app_state={})
    transport = _Transport()
    protocol.connection_made(transport)  # type: ignore[arg-type]
    protocol.data_received(f"GET {path} HTTP/1.1\r\nHost: testserver\r\nCookie: {cookie}\r\nConnection: close\r\n\r\n".encode())
    for _ in range(500):
        if transport.closed:
            break
        await asyncio.sleep(0.01)
    return transport.buffer


def test_no_token_code_verifier_claim_or_session_id_reaches_a_log_span_or_audit_row(db, monkeypatch, caplog, capfd):
    from dataclasses import replace

    from app import mock_idp as mock_idp_module
    from app.coach import personas

    pilot = tuple(replace(p, id=C_UID) if p.id == "noor" else p for p in personas.PERSONAS)  # noor's id is now the canary
    monkeypatch.setattr(personas, "PERSONAS", pilot)
    monkeypatch.setattr(mock_idp_module, "PERSONAS", pilot)
    monkeypatch.setenv("TELEMETRY_EXPORTER", "console")
    caplog.set_level(logging.DEBUG)
    app = create_app(Settings(db_url=db.url, dist_dir=None, scripted_delay=False, signin=load_signin(ENV)))
    idp = app.state.mock_idp
    idp.extra_claims = {"email": C_EMAIL, "department_note": C_EXTRA}
    idp.claims_for_next_token = {}
    secrets_seen: dict[str, str] = {}
    inner = idp.transport()

    def spy(request: httpx.Request) -> httpx.Response:
        response = inner.handle_request(request)
        if request.method == "POST":
            form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
            response.read()
            tokens = json.loads(response.content) if response.status_code == 200 else {}
            secrets_seen.update(
                code=form["code"], code_verifier=form["code_verifier"], client_assertion=form["client_assertion"],
                id_token=tokens.get("id_token", ""), access_token=tokens.get("access_token", ""),
            )  # fmt: skip
        return response

    idp.transport = lambda: httpx.MockTransport(spy)
    spans = InMemorySpanExporter()
    with browser(app) as c:
        telemetry_filter = telemetry.attach_exporter(spans)
        # the whole sign-in, with the callback through uvicorn so its access log runs
        r = c.get("/api/auth/login", follow_redirects=False)
        query = {k: v[0] for k, v in parse_qs(urlsplit(r.headers["location"]).query).items()}
        secrets_seen.update(state=query["state"], nonce=query["nonce"], code_challenge=query["code_challenge"])
        callback = c.get(r.headers["location"] + f"&login_as={C_UID}", follow_redirects=False).headers["location"]
        login_cookie = c.cookies.get(LOGIN_COOKIE)
        secrets_seen["login_cookie"] = login_cookie
        raw = c.portal.call(get_via_uvicorn, app, urlsplit(callback).path + "?" + urlsplit(callback).query, f"{LOGIN_COOKIE}={login_cookie}")
        assert raw.startswith(b"HTTP/1.1 302")
        session_cookie = next(line.split(b";")[0].split(b"=", 1)[1].decode() for line in raw.split(b"\r\n") if line.lower().startswith(b"set-cookie: " + SESSION_COOKIE.lower().encode() + b"=") and b"Max-Age=0" not in line)
        secrets_seen["session_cookie"] = session_cookie
        c.cookies.set(SESSION_COOKIE, session_cookie)
        # use the session, then the failure paths (a replayed callback, a forged state, a bad token), then sign out
        assert c.get("/api/me").json()["userId"] == C_UID
        assert c.get("/api/drafts").status_code == 200
        assert c.get("/api/career-runway/goals").status_code in (200, 503)  # the mock SuccessFactors doesn't know the canary person: an error path, watched too
        c.get(callback, follow_redirects=False)  # replay
        c.get("/api/auth/callback?code=forged-code-CANARYforged&state=forged-state", follow_redirects=False)
        idp.claims_for_next_token = {"nonce": "wrong"}
        r2 = c.get("/api/auth/login", follow_redirects=False)
        bad = c.get(r2.headers["location"] + f"&login_as={C_UID}", follow_redirects=False).headers["location"]
        c.get(bad, follow_redirects=False)
        assert c.post("/api/auth/logout", headers=SAFE_ORIGIN).status_code == 200
        audit_rows = db.audit_rows()
        telemetry_filter  # noqa: B018 - kept attached until the with-block ends
    captured = capfd.readouterr()
    watched = streams(spans, caplog, captured, audit_rows)
    assert len(spans.get_finished_spans()) >= 1 and any(r.name == "uvicorn.access" for r in caplog.records)  # spans and the access log really ran
    assert any("/api/auth/callback?<redacted>" in r.getMessage() for r in caplog.records if r.name == "uvicorn.access")
    assert {"code", "code_verifier", "client_assertion", "id_token", "access_token", "state", "nonce", "login_cookie", "session_cookie"} <= secrets_seen.keys()
    assert all(secrets_seen.values())
    values = {**secrets_seen, "claim_email": C_EMAIL, "claim_extra": C_EXTRA, "forged_code": "CANARYforged", "user_id_claim": C_UID}
    leaked = {name: sorted(k for k, v in values.items() if v and v in text) for name, text in watched.items()}
    assert {k: v for k, v in leaked.items() if v} == {}
    # the audit log has no sign-in events at all: nothing about a person's sign-in is metadata the log carries
    assert {r["event_type"] for r in audit_rows} <= {"app_started", "sf_token_exchange"}


def test_the_detection_sees_a_planted_value_and_the_unfiltered_callback_line(db, monkeypatch, caplog, capfd):
    """Negative controls. If these found nothing, the test above would prove nothing."""
    caplog.set_level(logging.DEBUG)
    app = create_app(Settings(db_url=db.url, dist_dir=None, scripted_delay=False, signin=load_signin(ENV)))
    spans = InMemorySpanExporter()
    with browser(app) as c:
        r = c.get("/api/auth/login", follow_redirects=False)
        callback = c.get(r.headers["location"] + "&login_as=noor", follow_redirects=False).headers["location"]
        code = parse_qs(urlsplit(callback).query)["code"][0]
        logging.getLogger("goal_coach.web").error("planted %s", code)  # a leak of the code
        # without the redaction filter, uvicorn's access log prints the code (what the filter exists to stop)
        access = logging.getLogger("uvicorn.access")
        for f in list(access.filters):
            access.removeFilter(f)
        c.portal.call(get_via_uvicorn, app, urlsplit(callback).path + "?" + urlsplit(callback).query, f"{LOGIN_COOKIE}={c.cookies.get(LOGIN_COOKIE)}")
    watched = streams(spans, caplog, capfd.readouterr(), [])
    assert code in watched["logs"]
    assert sum(code in r.getMessage() for r in caplog.records if r.name == "uvicorn.access") == 1
