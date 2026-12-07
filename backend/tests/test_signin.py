"""Sign-in: OIDC through a backend-for-frontend, against the mock provider (no network). Authorization code + PKCE,
private-key-JWT client authentication, the `__Host-` session cookie, rotation at login, idle and absolute timeouts,
CSRF, logout, the persona header refused under sign-in, the signed-in id wired into SuccessFactors, and per-user
rate limits shared across replicas. Runs on SQLite and (npm run test:api:mssql) Azure SQL."""

from __future__ import annotations

import base64
import json
import logging
import re
from datetime import datetime, timedelta
from urllib.parse import parse_qs, urlsplit

import httpx
import jwt
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app import oidc as oidc_mod
from app.db import rate_hit, server_session
from app.oidc import OidcClient, OidcError, load_client_key
from app.mock_idp import MockIdp
from app.server_sessions import digest
from app.settings import Settings
from app.signin import CSRF_HEADER, LOGIN_COOKIE, SESSION_COOKIE, SignInConfigError, load_signin
from app.web import RedactAuthCallback, create_app
from conftest import H
from test_api import goal

ENV = {"OIDC_MODE": "mock", "OIDC_REDIRECT_URI": "https://testserver/api/auth/callback", "OIDC_USER_ID_CLAIM": "employee_id"}
SAFE_ORIGIN = {"Origin": "https://testserver", CSRF_HEADER: "1"}


def app_on(db, env=None, **kw):
    cfg = load_signin({**ENV, **(env or {})})
    return create_app(Settings(db_url=db.url, dist_dir=None, scripted_delay=False, signin=cfg, **kw))


def browser(app) -> TestClient:
    return TestClient(app, base_url="https://testserver")  # Secure cookies need https


def sign_in(c: TestClient, user: str = "noor", return_to: str | None = None) -> httpx.Response:
    """The browser's three hops: /api/auth/login, the provider's authorize page, /api/auth/callback. Returns the last."""
    r = c.get("/api/auth/login", params={"return_to": return_to} if return_to else None, follow_redirects=False)
    assert r.status_code == 302, r.text
    authorize = c.get(r.headers["location"] + f"&login_as={user}", follow_redirects=False)
    assert authorize.status_code == 302, authorize.text
    return c.get(authorize.headers["location"], follow_redirects=False)


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 12, 3, 9, 0, 0)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kw) -> None:
        self.now += timedelta(**kw)


def set_cookies(r: httpx.Response) -> list[str]:
    return r.headers.get_list("set-cookie")


# -- the flow ---------------------------------------------------------------------------------------------------------


def test_login_callback_me_and_logout_with_the_mock_provider(db):
    with browser(app_on(db)) as c:
        assert c.get("/api/me").json() == {"signInConfigured": True, "authenticated": False, "userId": None, "name": None, "admin": False}
        assert c.get("/api/drafts").status_code == 401 and c.get("/api/personas").status_code == 401
        done = sign_in(c, "noor", return_to="/#/goals")
        assert done.status_code == 302 and done.headers["location"] == "/#/goals"
        me = c.get("/api/me").json()
        assert me["authenticated"] is True and me["userId"] == "noor" and me["name"] and me["admin"] is False
        assert c.get("/api/drafts").status_code == 200  # no persona header: the session is the identity
        assert [p["id"] for p in c.get("/api/personas").json()["personas"]] == ["noor"]  # the signed-in person alone
        out = c.post("/api/auth/logout", headers=SAFE_ORIGIN)
        assert out.status_code == 200 and out.json()["endSessionUrl"].startswith("https://testserver/api/mock-idp/logout?")
        assert "client_id=goal-coach-mock" in out.json()["endSessionUrl"] and "id_token_hint" not in out.json()["endSessionUrl"]  # the provider's own session is ended; no token goes to the browser
        assert c.get("/api/me").json()["authenticated"] is False and c.get("/api/drafts").status_code == 401


def test_the_session_cookie_has_the_host_prefix_and_every_flag(db):
    with browser(app_on(db)) as c:
        done = sign_in(c)
        (session,) = [s for s in set_cookies(done) if s.startswith(SESSION_COOKIE + "=") and "Max-Age=0" not in s]
        low = session.lower()
        assert SESSION_COOKIE.startswith("__Host-")
        assert "httponly" in low and "secure" in low and "samesite=lax" in low and "path=/" in low
        assert "domain" not in low  # `__Host-` forbids it
        assert "max-age" not in low and "expires" not in low  # a session cookie: the timeouts are the server's
        value = session.split(";")[0].split("=", 1)[1]
        assert re.fullmatch(r"[A-Za-z0-9_-]{43}", value)  # opaque: random, no claims, not a JWT
        # the sign-in-in-progress cookie has the same flags and is cleared when it's used
        first = c.get("/api/auth/login", follow_redirects=False)
        (login,) = set_cookies(first)
        assert login.startswith(LOGIN_COOKIE + "=") and "httponly" in login.lower() and "secure" in login.lower() and "samesite=lax" in login.lower() and "domain" not in login.lower()
        assert any(s.startswith(LOGIN_COOKIE) and "Max-Age=0" in s for s in set_cookies(done))


def test_the_authorization_request_uses_pkce_state_nonce_and_the_configured_scopes(db):
    with browser(app_on(db, {"OIDC_SCOPES": "openid profile employee"})) as c:
        r = c.get("/api/auth/login", follow_redirects=False)
        url = urlsplit(r.headers["location"])
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        assert url.path == "/api/mock-idp/authorize" and q["response_type"] == "code" and q["client_id"] == "goal-coach-mock"
        assert q["redirect_uri"] == "https://testserver/api/auth/callback" and q["scope"] == "openid profile employee"
        assert q["code_challenge_method"] == "S256" and len(q["code_challenge"]) == 43 and len(q["state"]) >= 24 and len(q["nonce"]) >= 24
        assert r.headers["cache-control"] == "no-store"


def test_tokens_and_claims_never_reach_the_browser(db):
    canary = "CANARYclaim-5d1e"
    app = app_on(db)
    app.state.mock_idp.extra_claims = {"email": f"{canary}@example.invalid"}
    seen: list[str] = []
    issued: list[dict] = []
    inner = app.state.mock_idp.transport()

    def spy(request: httpx.Request) -> httpx.Response:
        response = inner.handle_request(request)
        if request.method == "POST":
            response.read()
            issued.append(json.loads(response.content))
        return response

    app.state.mock_idp.transport = lambda: httpx.MockTransport(spy)
    with browser(app) as c:
        seen.append(json.dumps(dict(c.get("/api/me").headers)))
        r = c.get("/api/auth/login", follow_redirects=False)
        seen.append(str(r.headers))
        authorize = c.get(r.headers["location"] + "&login_as=noor", follow_redirects=False)
        seen.append(str(authorize.headers))
        done = c.get(authorize.headers["location"], follow_redirects=False)
        seen.append(str(done.headers) + done.text)
        for path in ("/api/me", "/api/drafts", "/api/personas", "/api/career-runway/goals"):
            res = c.get(path)
            seen.append(str(res.headers) + res.text)
        with db.engine().connect() as conn:  # and the server keeps no token either: the session row is an id and a display name
            stored = " ".join(conn.execute(select(server_session.c.data)).scalars())
        seen.append(str(c.post("/api/auth/logout", headers=SAFE_ORIGIN).text))
    (tokens,) = issued
    blob = "\n".join(seen)
    assert tokens["id_token"].count(".") == 2 and tokens["access_token"]
    for secret in (tokens["id_token"], tokens["access_token"], canary):
        assert secret not in blob and secret not in stored  # not in any response, header or cookie, and not in the database
    assert "code_verifier" not in blob and "client_assertion" not in blob and "id_token" not in blob


def test_the_code_is_single_use_and_a_replayed_callback_fails(db):
    with browser(app_on(db)) as c:
        r = c.get("/api/auth/login", follow_redirects=False)
        callback = c.get(r.headers["location"] + "&login_as=noor", follow_redirects=False).headers["location"]
        assert c.get(callback, follow_redirects=False).headers["location"] == "/"
        c.post("/api/auth/logout", headers=SAFE_ORIGIN)
        again = c.get(callback, follow_redirects=False)  # the same code and state, a second time
        assert again.status_code == 302 and "signin_error=state" in again.headers["location"]
        assert c.get("/api/me").json()["authenticated"] is False


@pytest.mark.parametrize(
    ("tamper", "error"),
    [
        ({"nonce": "not-the-nonce"}, "id_token"),
        ({"aud": "someone-elses-client"}, "id_token"),
        ({"iss": "https://evil.example"}, "id_token"),
        ({"exp": 1}, "id_token"),
        ({"employee_id": None}, "no_user_id"),
        ({"employee_id": "  "}, "no_user_id"),
        ({"employee_id": "00999999"}, "not_in_pilot"),
    ],
)
def test_a_bad_id_token_or_an_unknown_person_creates_no_session(db, tamper, error):
    app = app_on(db)
    with browser(app) as c:
        app.state.mock_idp.claims_for_next_token = tamper
        done = sign_in(c)
        assert done.status_code == 302 and f"signin_error={error}" in done.headers["location"]
        assert not any(s.startswith(SESSION_COOKIE + "=") and "Max-Age=0" not in s for s in set_cookies(done))
        assert c.get("/api/me").json()["authenticated"] is False
    with db.engine().connect() as conn:
        assert conn.execute(select(func.count()).select_from(server_session).where(server_session.c.kind == "user")).scalar_one() == 0


def test_a_wrong_state_a_missing_login_cookie_and_a_provider_error_all_fail_closed(db):
    with browser(app_on(db)) as c:
        r = c.get("/api/auth/login", follow_redirects=False)
        callback = c.get(r.headers["location"] + "&login_as=noor", follow_redirects=False).headers["location"]
        bad_state = callback.replace("state=", "state=x")
        assert "signin_error=state" in c.get(bad_state, follow_redirects=False).headers["location"]
        # the login was spent by the failed attempt: the real callback can't be used now either
        assert "signin_error=state" in c.get(callback, follow_redirects=False).headers["location"]
    with browser(app_on(db)) as fresh:  # no login cookie at all: a callback from nowhere (login CSRF)
        assert "signin_error=state" in fresh.get("/api/auth/callback?code=abc&state=def", follow_redirects=False).headers["location"]
    with browser(app_on(db)) as c:
        r = c.get("/api/auth/login", follow_redirects=False)
        state = parse_qs(urlsplit(r.headers["location"]).query)["state"][0]
        assert "signin_error=provider" in c.get(f"/api/auth/callback?error=access_denied&state={state}", follow_redirects=False).headers["location"]


@pytest.mark.parametrize("target", ["//evil.example/x", "https://evil.example", "/\\evil.example", "javascript:alert(1)", "/a/../../etc", "evil"])
def test_return_to_is_a_path_on_this_site_or_nothing(db, target):
    with browser(app_on(db)) as c:
        done = sign_in(c, return_to=target)
        assert done.headers["location"] == "/"


def test_the_client_authenticates_with_a_private_key_jwt_and_pkce(db):
    app = app_on(db)
    seen: list[dict] = []
    inner = app.state.mock_idp.transport()

    def spy(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            seen.append({k: v[0] for k, v in parse_qs(request.content.decode()).items()})
        return inner.handle_request(request)

    app.state.mock_idp.transport = lambda: httpx.MockTransport(spy)
    with browser(app) as c:
        assert sign_in(c).headers["location"] == "/"
    (form,) = seen
    assert form["grant_type"] == "authorization_code" and form["client_assertion_type"] == "urn:ietf:params:oauth:client-assertion-type:jwt-bearer"
    assert "client_secret" not in form and len(form["code_verifier"]) >= 43
    claims = jwt.decode(form["client_assertion"], options={"verify_signature": False})
    assert claims["iss"] == claims["sub"] == "goal-coach-mock" and claims["aud"] == "https://testserver/api/mock-idp/token"
    assert claims["exp"] - claims["iat"] <= 60 and len(claims["jti"]) == 32
    assert jwt.get_unverified_header(form["client_assertion"])["alg"] == "RS256"


def test_a_provider_that_doesnt_know_our_key_refuses_the_exchange(db):
    from cryptography.hazmat.primitives.asymmetric import rsa

    app = app_on(db)
    app.state.mock_idp._client_public_key = rsa.generate_private_key(public_exponent=65537, key_size=2048).public_key()  # a different registered key
    with browser(app) as c:
        done = sign_in(c)
        assert "signin_error=token" in done.headers["location"] and c.get("/api/me").json()["authenticated"] is False


# -- rotation, timeouts -----------------------------------------------------------------------------------------------


def test_the_session_id_is_new_at_login_and_a_planted_one_is_dead(db):
    app = app_on(db)
    with browser(app) as c:
        planted = "planted-by-an-attacker-0123456789abcdefghi"  # session fixation: a cookie set before login
        c.cookies.set(SESSION_COOKIE, planted)
        before = app.state.server_sessions.create("user", "imani", {})  # and a real older session of someone else
        c.cookies.set(SESSION_COOKIE, before)
        done = sign_in(c, "noor")
        after = next(s for s in set_cookies(done) if s.startswith(SESSION_COOKIE + "=") and "Max-Age=0" not in s).split(";")[0].split("=", 1)[1]
        assert after not in (planted, before)
        sessions = app.state.server_sessions
        assert sessions.get(before, "user", idle=timedelta(hours=1), absolute=timedelta(hours=1)) is None  # the presented id was deleted at login
        assert sessions.get(after, "user", idle=timedelta(hours=1), absolute=timedelta(hours=1)).subject == "noor"
        assert c.get("/api/me").json()["userId"] == "noor"
        # signing in again rotates again
        second = sign_in(c, "noor")
        after2 = next(s for s in set_cookies(second) if s.startswith(SESSION_COOKIE + "=") and "Max-Age=0" not in s).split(";")[0].split("=", 1)[1]
        assert after2 != after and sessions.get(after, "user", idle=timedelta(hours=1), absolute=timedelta(hours=1)) is None


def test_idle_and_absolute_timeouts_are_config_and_enforced_on_every_request(db):
    clock = Clock()
    app = app_on(db, {"GOAL_COACH_SESSION_IDLE_MINUTES": "30", "GOAL_COACH_SESSION_ABSOLUTE_HOURS": "2"})
    with browser(app) as c:
        app.state.server_sessions._now = clock
        sign_in(c)
        assert c.get("/api/drafts").status_code == 200
        clock.advance(minutes=29)
        assert c.get("/api/drafts").status_code == 200  # a request inside the idle window keeps it alive
        clock.advance(minutes=29)
        assert c.get("/api/drafts").status_code == 200
        clock.advance(minutes=29)
        assert c.get("/api/drafts").status_code == 200
        clock.advance(minutes=29)  # 1h56 in
        assert c.get("/api/drafts").status_code == 200
        clock.advance(minutes=29)  # 2h25 in, never idle for 30 minutes: past the absolute lifetime
        assert c.get("/api/drafts").status_code == 401 and c.get("/api/me").json()["authenticated"] is False
        sign_in(c)
        clock.advance(minutes=31)  # idle too long
        assert c.get("/api/drafts").status_code == 401


def test_the_sign_in_in_progress_expires_after_ten_minutes(db):
    clock = Clock()
    app = app_on(db)
    with browser(app) as c:
        app.state.server_sessions._now = clock
        r = c.get("/api/auth/login", follow_redirects=False)
        callback = c.get(r.headers["location"] + "&login_as=noor", follow_redirects=False).headers["location"]
        clock.advance(minutes=11)
        assert "signin_error=state" in c.get(callback, follow_redirects=False).headers["location"]


def test_expired_sign_ins_and_sessions_are_swept_by_later_sign_ins(db, monkeypatch):
    clock = Clock()
    app = app_on(db)
    with browser(app) as c:
        app.state.server_sessions._now = clock
        for _ in range(3):
            c.get("/api/auth/login", follow_redirects=False)  # abandoned sign-ins
        sign_in(c)
        clock.advance(hours=9)  # every one of them is past its lifetime
        monkeypatch.setattr("app.auth_routes.secrets.randbelow", lambda n: 0)
        c.get("/api/auth/login", follow_redirects=False)
        with db.engine().connect() as conn:
            assert conn.execute(select(func.count()).select_from(server_session)).scalar_one() == 1  # only the newest sign-in


# -- CSRF -------------------------------------------------------------------------------------------------------------


def test_state_changing_requests_need_the_custom_header_and_an_allowed_origin(db):
    app = app_on(db, {"GOAL_COACH_ALLOWED_ORIGINS": "https://app.example.test"})
    body = goal(source="self", position=0)
    url = "/api/drafts/9b2d6b0e-2f6e-4f0e-8d0a-2f6d3b1a1c11"
    with browser(app) as c:
        sign_in(c)
        assert c.put(url, json=body).status_code == 403  # a cookie alone is not enough
        assert c.put(url, json=body, headers={CSRF_HEADER: "1"}).status_code == 403  # header but no Origin
        assert c.put(url, json=body, headers={"Origin": "https://testserver"}).status_code == 403  # Origin but no header
        assert c.put(url, json=body, headers={**SAFE_ORIGIN, "Origin": "https://evil.example"}).status_code == 403  # a cross-site page
        assert c.put(url, json=body, headers={**SAFE_ORIGIN, "Origin": "null"}).status_code == 403  # a sandboxed frame
        assert c.put(url, json=body, headers={**SAFE_ORIGIN, "Origin": "https://testserver.evil.example"}).status_code == 403
        assert c.delete(url, headers={"Origin": "https://testserver"}).status_code == 403
        assert c.post("/api/auth/logout").status_code == 403 and c.get("/api/me").json()["authenticated"] is True  # logout needs it too
        assert c.put(url, json=body, headers=SAFE_ORIGIN).status_code == 200  # the SPA's own origin
        assert c.put(url, json=body, headers={**SAFE_ORIGIN, "Origin": "https://app.example.test"}).status_code == 200  # a configured extra origin
        assert c.get("/api/drafts").status_code == 200  # reads need neither
        assert c.delete(url, headers=SAFE_ORIGIN).status_code == 204


def test_without_sign_in_there_is_no_csrf_check_and_the_demo_works_as_before(db):
    with TestClient(create_app(Settings(db_url=db.url, dist_dir=None, scripted_delay=False, signin=None))) as c:
        assert c.get("/api/me").json() == {"signInConfigured": False, "authenticated": False, "userId": None, "name": None, "admin": False}
        assert c.get("/api/drafts", headers=H("noor")).status_code == 200
        assert c.post("/api/coach/sessions", headers=H("noor")).status_code == 201  # no Origin, no custom header
        assert c.get("/api/auth/login", follow_redirects=False).status_code == 404 and c.post("/api/auth/logout").status_code == 404


# -- the persona header ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize("coach_mode", ["scripted", "live", "off"])
def test_the_persona_header_is_refused_whenever_sign_in_is_configured_in_every_mode(db, coach_mode):
    from app.coach_mode import set_mode
    from app.killswitch import ModeStore
    from app.telemetry import audit

    app = app_on(db, coach_mode_cache_seconds=0)
    with browser(app) as c:
        if coach_mode != "scripted":
            audit.init(app.state.mode_store.engine)
            set_mode(ModeStore(app.state.mode_store.engine, "scripted", 0), coach_mode, "ops-test")
        for path in ("/api/drafts", "/api/personas", "/api/me", "/api/health", "/api/grounding"):
            r = c.get(path, headers=H("noor"))  # without a session
            assert r.status_code == 400 and "persona header" in r.json()["detail"], path
        sign_in(c, "imani")
        for path in ("/api/drafts", "/api/personas", "/api/me"):
            assert c.get(path, headers=H("noor")).status_code == 400  # with a valid session too: never honoured
            assert c.get(path, headers={"X-Demo-Persona": ""}).status_code == 400  # even empty
        assert c.get("/api/me").json()["userId"] == "imani"


def test_the_persona_header_still_works_when_sign_in_is_not_configured(db):
    with TestClient(create_app(Settings(db_url=db.url, dist_dir=None, scripted_delay=False, signin=None))) as c:
        assert c.get("/api/drafts", headers=H("noor")).status_code == 200


# -- the signed-in id reaches SuccessFactors ------------------------------------------------------------------------------


def test_the_signed_in_person_is_the_one_the_successfactors_token_asserts_and_logout_drops_it(db):
    app = app_on(db)
    with browser(app) as c:
        sign_in(c, "noor")
        assert c.get("/api/career-runway/goals").status_code == 200
        cache = app.state.connectors.sf.tokens.cache._tokens  # (user id, session id) -> token
        (user, session_id), = cache.keys()
        assert user == "noor" and not session_id.startswith("stub-")  # the sign-in's own session, not the demo stub
        with db.engine().connect() as conn:
            assert conn.execute(select(server_session.c.id).where(server_session.c.kind == "user")).scalar_one() == session_id
        # another person on the same replica gets their own entry, never noor's
        other = browser(app)  # a second browser on the same replica (no second lifespan)
        sign_in(other, "imani")
        assert other.get("/api/career-runway/goals").status_code == 200
        assert {k[0] for k in cache} == {"noor", "imani"}
        assert c.post("/api/auth/logout", headers=SAFE_ORIGIN).status_code == 200
        assert {k[0] for k in cache} == {"imani"}  # logout cleared noor's SuccessFactors token cache (end_session)


# -- three replicas ----------------------------------------------------------------------------------------------------


def test_a_sign_in_begun_on_one_replica_ends_on_another_and_logout_on_a_third_ends_it_everywhere(db):
    apps = [app_on(db) for _ in range(3)]
    with browser(apps[0]) as a, browser(apps[1]) as b, browser(apps[2]) as c:
        # One provider for all three (each replica's own mock is a separate in-process provider, which a real
        # PingFederate isn't): replicas 2 and 3 talk to replica 1's.
        for app in apps[1:]:
            app.state.oidc.http, app.state.oidc._key = apps[0].state.oidc.http, apps[0].state.oidc._key
        r = a.get("/api/auth/login", follow_redirects=False)  # replica 1 starts the sign-in: its state goes to the database
        callback = a.get(r.headers["location"] + "&login_as=noor", follow_redirects=False).headers["location"]
        with db.engine().connect() as conn:
            assert conn.execute(select(func.count()).select_from(server_session).where(server_session.c.kind == "login")).scalar_one() == 1
        b.cookies.update(a.cookies)  # the browser's next request lands on replica 2 (a load balancer, no stickiness)
        done = b.get(callback, follow_redirects=False)  # ... and replica 2 completes the sign-in
        assert done.headers["location"] == "/"
        for jar in (a, c):
            jar.cookies.update(b.cookies)
            assert jar.get("/api/me").json()["userId"] == "noor" and jar.get("/api/drafts").status_code == 200
        assert c.post("/api/auth/logout", headers=SAFE_ORIGIN).status_code == 200  # replica 3 signs out
        assert [x.get("/api/me").json()["authenticated"] for x in (a, b, c)] == [False] * 3


# -- rate limits ---------------------------------------------------------------------------------------------------------


def test_per_user_rate_limits_are_counted_in_the_shared_database_across_replicas(db):
    apps = [app_on(db, rate_limit_api_per_minute=6, rate_limit_coach_per_minute=0) for _ in range(3)]
    clock = [1000.0]
    with browser(apps[0]) as a, browser(apps[1]) as b, browser(apps[2]) as c:
        for app in apps:
            app.state.rate_limiter._clock = lambda: clock[0]
        for jar in (a, b, c):
            sign_in(jar, "noor")
        replicas = [a, b, c]
        statuses = [replicas[i % 3].get("/api/drafts").status_code for i in range(9)]  # round robin: 3 replicas, 9 requests
        assert statuses == [200] * 6 + [429] * 3  # six allowed in total, not six per replica
        limited = c.get("/api/drafts")
        assert limited.status_code == 429 and int(limited.headers["retry-after"]) >= 1 and "Try again" in limited.json()["detail"]
        # another person has their own allowance
        other = browser(apps[1])
        sign_in(other, "imani")
        assert other.get("/api/drafts").status_code == 200
        # and the window slides
        clock[0] += 61
        assert a.get("/api/drafts").status_code == 200


def test_the_coach_has_its_own_stricter_limit_and_zero_turns_a_limit_off(db):
    app = app_on(db, rate_limit_api_per_minute=0, rate_limit_coach_per_minute=3)
    with browser(app) as c:
        sign_in(c)
        sid = c.post("/api/coach/sessions", headers=SAFE_ORIGIN).json()["session"]["id"]
        codes = [c.post(f"/api/coach/sessions/{sid}/events", json={"event": {"type": "start"}}, headers=SAFE_ORIGIN).status_code for _ in range(4)]
        assert codes == [200, 200, 429, 429]  # the session start used the first of the three
        assert all(c.get("/api/drafts").status_code == 200 for _ in range(20))  # api limit 0: off


def test_the_rate_limit_table_holds_only_the_current_window(db):
    app = app_on(db, rate_limit_api_per_minute=100)
    clock = [1000.0]
    with browser(app) as c:
        app.state.rate_limiter._clock = lambda: clock[0]
        sign_in(c)
        for _ in range(5):
            c.get("/api/drafts")
        clock[0] += 120
        c.get("/api/drafts")
        with db.engine().connect() as conn:
            assert conn.execute(select(func.count()).select_from(rate_hit)).scalar_one() == 1


# -- configuration -----------------------------------------------------------------------------------------------------


def key_pem() -> str:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()


@pytest.fixture
def live(tmp_path):
    """A complete live configuration: the key and the pilot list are mounted files, as on a server."""
    (tmp_path / "oidc.pem").write_text(key_pem())
    (tmp_path / "pilot.txt").write_text("00123456\n")
    return {
        "OIDC_MODE": "live", "OIDC_ISSUER": "https://sso.example.test/", "OIDC_CLIENT_ID": "goal-coach", "OIDC_REDIRECT_URI": "https://goals.example.test/api/auth/callback",
        "OIDC_USER_ID_CLAIM": "peoplesoft_id", "OIDC_CLIENT_KEY_FILE": str(tmp_path / "oidc.pem"), "GOAL_COACH_PILOT_FILE": str(tmp_path / "pilot.txt"), "GOAL_COACH_ENV": "nonprod",
    }  # fmt: skip


@pytest.mark.parametrize(
    ("change", "names"),
    [
        ({"OIDC_MODE": "sometimes"}, "OIDC_MODE"),
        ({"OIDC_ISSUER": "http://sso.example.test"}, "OIDC_ISSUER"),
        ({"OIDC_ISSUER": ""}, "OIDC_ISSUER"),
        ({"OIDC_CLIENT_ID": ""}, "OIDC_CLIENT_ID"),
        ({"OIDC_REDIRECT_URI": "http://goals.example.test/api/auth/callback"}, "OIDC_REDIRECT_URI"),
        ({"OIDC_USER_ID_CLAIM": ""}, "OIDC_USER_ID_CLAIM"),
        ({"GOAL_COACH_PILOT_FILE": ""}, "GOAL_COACH_PILOT_FILE is required"),
        ({"OIDC_CLIENT_KEY_FILE": ""}, "OIDC_CLIENT_KEY_FILE"),
        ({"OIDC_CLIENT_KEY": "-----BEGIN PRIVATE KEY-----"}, "Set OIDC_CLIENT_KEY or OIDC_CLIENT_KEY_FILE, not both"),
        ({"OIDC_CLIENT_KEY_FILE": "/nope/missing.pem"}, "OIDC_CLIENT_KEY_FILE can't be read"),
        ({"GOAL_COACH_PILOT": "00123456"}, "Set GOAL_COACH_PILOT or GOAL_COACH_PILOT_FILE, not both"),
        ({"GOAL_COACH_PILOT_FILE": "/nope/pilot.txt"}, "GOAL_COACH_PILOT_FILE can't be read"),
        ({"OIDC_SCOPES": "profile"}, "OIDC_SCOPES"),
        ({"OIDC_CLIENT_ALG": "HS256"}, "OIDC_CLIENT_ALG"),
        ({"OIDC_ID_TOKEN_ALGS": "none"}, "OIDC_ID_TOKEN_ALGS"),
        ({"OIDC_ID_TOKEN_ALGS": "HS256 RS256"}, "OIDC_ID_TOKEN_ALGS"),
        ({"GOAL_COACH_SESSION_IDLE_MINUTES": "600", "GOAL_COACH_SESSION_ABSOLUTE_HOURS": "8"}, "idle timeout"),
        ({"GOAL_COACH_SESSION_IDLE_MINUTES": "soon"}, "must be numbers"),
    ],
)
def test_bad_sign_in_configuration_is_refused_and_names_the_variable_not_a_value(live, change, names):
    with pytest.raises(SignInConfigError) as e:
        load_signin({**live, **change})
    assert names in str(e.value) and "BEGIN PRIVATE KEY" not in str(e.value)


def test_sign_in_is_off_by_default_and_live_needs_the_pingfederate_values(live):
    assert load_signin({}) is None and load_signin({"OIDC_MODE": "off"}) is None
    cfg = load_signin(live)
    assert cfg.issuer == "https://sso.example.test" and cfg.user_id_claim == "peoplesoft_id" and cfg.mode == "live"
    assert cfg.client_key_pem.startswith("-----BEGIN PRIVATE KEY-----") and "BEGIN" not in repr(cfg) and "pilot" not in repr(cfg).lower()  # the key and the list are never printed
    assert cfg.idle == timedelta(minutes=30) and cfg.absolute == timedelta(hours=8)
    assert cfg.allowed_origins == {"https://goals.example.test"}


def test_the_mock_provider_is_for_local_development_not_a_server():
    assert load_signin({**ENV, "GOAL_COACH_ENV": "local"}) is not None and load_signin({**ENV, "GOAL_COACH_ENV": "demo"}) is not None
    for environment in ("nonprod", "production"):
        with pytest.raises(SignInConfigError, match="mock"):
            load_signin({**ENV, "GOAL_COACH_ENV": environment})


# -- the live client against the mock provider, with the key read from a file --------------------------------------------


def test_a_live_configured_client_reads_its_key_from_a_file_and_completes_the_flow(live, tmp_path):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = tmp_path / "oidc-client.pem"
    pem.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    cfg = load_signin({**live, "OIDC_CLIENT_KEY_FILE": str(pem), "OIDC_CLIENT_KEY_ID": "registered-kid-1", "OIDC_ID_TOKEN_ALGS": "RS256"})
    idp_cfg = load_signin({**ENV, "OIDC_REDIRECT_URI": cfg.redirect_uri})  # the mock provider, issuer under the redirect origin
    idp = MockIdp(idp_cfg, key.public_key())
    # the mock only answers for its own issuer and client id: point the live-style client at it
    live_cfg = cfg.__class__(**{**cfg.__dict__, "issuer": idp_cfg.issuer, "client_id": idp_cfg.client_id, "mode": "mock"})
    client = OidcClient(live_cfg, httpx.Client(transport=idp.transport()), load_client_key(cfg.client_key_pem))
    verifier, challenge = oidc_mod.pkce_pair()
    url = client.authorization_url("st", "nn", challenge)
    code = parse_qs(urlsplit(idp.authorize({k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}, "noor")).query)["code"][0]
    claims = client.validate_id_token(client.exchange_code(code, verifier), "nn")
    assert claims["employee_id"] == "noor" and claims["iss"] == idp_cfg.issuer  # (the mock names its claim by the config it was given)
    assert jwt.get_unverified_header(client.client_assertion())["kid"] == "registered-kid-1"
    with pytest.raises(OidcError) as e:
        load_client_key("not a pem")
    assert e.value.code == "client_key"


def test_a_discovery_document_for_the_wrong_issuer_is_refused():
    cfg = load_signin(ENV)
    liar = httpx.MockTransport(lambda request: httpx.Response(200, json={"issuer": "https://evil.example", "authorization_endpoint": "https://evil.example/a", "token_endpoint": "https://evil.example/t", "jwks_uri": "https://evil.example/j"}))
    client = OidcClient(cfg, httpx.Client(transport=liar), None)
    with pytest.raises(OidcError) as e:
        client.discovery()
    assert e.value.code == "discovery"


def test_an_id_token_signed_with_none_or_a_symmetric_algorithm_is_refused():
    cfg = load_signin(ENV)
    from cryptography.hazmat.primitives.asymmetric import rsa

    idp = MockIdp(cfg, rsa.generate_private_key(public_exponent=65537, key_size=2048).public_key())
    client = OidcClient(cfg, httpx.Client(transport=idp.transport()), None)
    claims = {"iss": cfg.issuer, "aud": cfg.client_id, "sub": "s", "iat": 2_000_000_000, "exp": 2_000_000_600, "nonce": "n"}
    unsigned = jwt.encode(claims, key=None, algorithm="none", headers={"kid": "mock-idp-key-1"})
    hs = jwt.encode(claims, "shared-secret-shared-secret-1234567", algorithm="HS256", headers={"kid": "mock-idp-key-1"})
    for token in (unsigned, hs, "not.a.jwt", ""):
        with pytest.raises(OidcError):
            client.validate_id_token(token, "n")


# -- logs ----------------------------------------------------------------------------------------------------------------


def test_the_access_log_drops_the_callbacks_query_string():
    f = RedactAuthCallback()
    record = logging.LogRecord("uvicorn.access", logging.INFO, "", 0, '%s - "%s %s HTTP/%s" %d', ("127.0.0.1:1", "GET", "/api/auth/callback?code=SECRETCODE&state=SECRETSTATE", "1.1", 302), None)
    assert f.filter(record) and "SECRET" not in record.getMessage() and "/api/auth/callback?<redacted>" in record.getMessage()
    other = logging.LogRecord("uvicorn.access", logging.INFO, "", 0, '%s - "%s %s HTTP/%s" %d', ("127.0.0.1:1", "GET", "/api/drafts?x=1", "1.1", 200), None)
    f.filter(other)
    assert "/api/drafts?x=1" in other.getMessage()


# -- the pilot allow-list ----------------------------------------------------------------------------------------------


def prod_app(db, pilot_path, environment="production"):
    """The mock provider with the app configured as a server: synthetic personas may not sign in."""
    from dataclasses import replace

    cfg = replace(load_signin({**ENV, "GOAL_COACH_PILOT_FILE": str(pilot_path)}), environment=environment)
    return create_app(Settings(db_url=db.url, dist_dir=None, scripted_delay=False, signin=cfg))


def pilot_file(tmp_path, *ids):
    path = tmp_path / "pilot.txt"
    path.write_text("# the pilot, one PeopleSoft id per line\n" + "\n".join(ids) + "\n")
    return path


def test_in_production_a_synthetic_persona_id_cannot_sign_in(db, tmp_path):
    with browser(prod_app(db, pilot_file(tmp_path, "00123456"))) as c:
        for synthetic in ("noor", "imani", "ken"):
            done = sign_in(c, synthetic)
            assert "signin_error=not_in_pilot" in done.headers["location"], synthetic
            assert c.get("/api/me").json()["authenticated"] is False
        assert c.get("/api/drafts").status_code == 401


def test_an_allow_listed_real_style_id_signs_in_without_being_in_personas_yaml(db, tmp_path):
    from app.coach.personas import get_persona

    assert get_persona("00123456") is None
    with browser(prod_app(db, pilot_file(tmp_path, "00123456", "00654321"))) as c:
        assert sign_in(c, "00123456").headers["location"] == "/"
        assert c.get("/api/me").json()["userId"] == "00123456"
        (me,) = c.get("/api/personas").json()["personas"]
        assert me["id"] == "00123456" and me["roleTitle"] == "" and me["division"] == ""  # a generic profile: no synthetic data
        assert c.get("/api/drafts").status_code == 200
        # the coach works for them: a session is stored whole (the persona isn't in personas.yaml) and continues
        sid = c.post("/api/coach/sessions", headers=SAFE_ORIGIN).json()["session"]["id"]
        r = c.post(f"/api/coach/sessions/{sid}/events", json={"event": {"type": "start"}}, headers=SAFE_ORIGIN)
        assert r.status_code == 200 and r.json()["changed"] is True
        r = c.post(f"/api/coach/sessions/{sid}/events", json={"event": {"type": "choose", "optionId": "run"}}, headers=SAFE_ORIGIN)
        assert r.status_code == 200


def test_an_id_that_is_not_on_the_list_is_refused_and_a_persona_on_the_list_gets_the_generic_profile(db, tmp_path):
    with browser(prod_app(db, pilot_file(tmp_path, "noor"))) as c:  # a synthetic id *is* on this list: it is a pilot person here
        assert "signin_error=not_in_pilot" in sign_in(c, "00999999").headers["location"]
        sign_in(c, "noor")
        (me,) = c.get("/api/personas").json()["personas"]
        assert me["id"] == "noor" and me["roleTitle"] == "" and me["division"] == ""  # not the synthetic Noor
    with browser(app_on(db, {"GOAL_COACH_PILOT_FILE": str(pilot_file(tmp_path, "00123456"))})) as c:  # local: both kinds sign in
        assert sign_in(c, "noor").headers["location"] == "/" and sign_in(c, "00123456").headers["location"] == "/"
        assert "signin_error=not_in_pilot" in sign_in(c, "00999999").headers["location"]


def test_the_list_is_reread_when_the_mount_changes_so_removal_takes_effect_on_the_next_request(db, tmp_path):
    path = pilot_file(tmp_path, "00123456")
    with browser(prod_app(db, path)) as c:
        sign_in(c, "00123456")
        assert c.get("/api/drafts").status_code == 200
        path.write_text("00777777\n")  # the mount is updated: the person is off the list
        assert c.get("/api/drafts").status_code == 403
        assert "signin_error=not_in_pilot" in sign_in(c, "00123456").headers["location"]
        assert sign_in(c, "00777777").headers["location"] == "/"


def test_a_missing_or_malformed_pilot_file_stops_startup_and_a_bad_reload_keeps_the_last_list(db, tmp_path, caplog):
    from app.pilot import PilotFileError, PilotList

    with pytest.raises(PilotFileError, match="can't be read"):
        PilotList({"GOAL_COACH_PILOT_FILE": str(tmp_path / "nope.txt")})
    bad = tmp_path / "bad.txt"
    bad.write_text("00123456\nnot an id!\n")
    with pytest.raises(PilotFileError, match="isn't a user id") as e:
        PilotList({"GOAL_COACH_PILOT_FILE": str(bad)})
    assert "not an id" not in str(e.value)
    good = pilot_file(tmp_path, "00123456", "00123457  # a trailing comment")
    pilot = PilotList({"GOAL_COACH_PILOT_FILE": str(good)})
    assert pilot.contains("00123456") and pilot.contains("00123457") and not pilot.contains("# a trailing comment")
    good.write_text("00123456\n???\n")
    with caplog.at_level(logging.ERROR, logger="goal_coach.pilot"):
        assert pilot.contains("00123456")  # the last good list stands
    assert "keeping the last good list" in caplog.text and "???" not in caplog.text


# -- logout: RP-initiated, no token to the browser --------------------------------------------------------------------


def test_logout_sends_client_id_and_post_logout_redirect_uri_and_deletes_the_local_session(db):
    app = app_on(db, {"OIDC_POST_LOGOUT_REDIRECT_URI": "https://testserver/signed-out"})
    with browser(app) as c:
        sign_in(c)
        url = c.post("/api/auth/logout", headers=SAFE_ORIGIN).json()["endSessionUrl"]
        q = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
        assert q == {"client_id": "goal-coach-mock", "post_logout_redirect_uri": "https://testserver/signed-out"}  # no id_token_hint
        assert c.get("/api/drafts").status_code == 401  # the local session is gone whatever the provider does
        with db.engine().connect() as conn:
            assert conn.execute(select(func.count()).select_from(server_session)).scalar_one() == 0


# -- the key and the pilot list follow secret_files: file form on a server, bare env value local only -----------------------------


@pytest.mark.parametrize("name", ["OIDC_CLIENT_KEY", "GOAL_COACH_PILOT"])
@pytest.mark.parametrize("environment", ["nonprod", "production"])
def test_a_bare_secret_in_the_environment_is_refused_in_nonprod_and_production(live, tmp_path, name, environment, caplog):
    file_var = f"{name}_FILE"
    bare = {**live, "GOAL_COACH_ENV": environment}
    del bare[file_var]
    bare[name] = key_pem() if name == "OIDC_CLIENT_KEY" else "00123456"
    with pytest.raises(SignInConfigError, match=f"{name} is set in the environment, which {environment} refuses") as e:
        load_signin(bare)
    assert "BEGIN" not in str(e.value) and "00123456" not in str(e.value)


@pytest.mark.parametrize("name", ["OIDC_CLIENT_KEY", "GOAL_COACH_PILOT"])
def test_a_bare_secret_works_in_local_warns_in_demo_and_is_never_allowed_alongside_its_file(live, name, caplog):
    file_var = f"{name}_FILE"
    value = key_pem() if name == "OIDC_CLIENT_KEY" else "00123456"
    bare = {k: v for k, v in live.items() if k != file_var}
    bare[name] = value
    assert load_signin({**bare, "GOAL_COACH_ENV": "local"}) is not None
    with caplog.at_level(logging.WARNING, logger="goal_coach.secrets"):
        assert load_signin({**bare, "GOAL_COACH_ENV": "demo"}) is not None
    assert f"{name} is set in the environment in demo" in caplog.text and "BEGIN" not in caplog.text
    for environment in ("local", "demo", "nonprod", "production"):
        with pytest.raises(SignInConfigError, match=f"Set {name} or {file_var}, not both"):
            load_signin({**live, name: value, "GOAL_COACH_ENV": environment})


def test_the_pilot_list_can_be_given_as_text_in_local_and_ids_may_be_comma_separated(live):
    from app.pilot import PilotList

    bare = {k: v for k, v in live.items() if k != "GOAL_COACH_PILOT_FILE"}
    cfg = load_signin({**bare, "GOAL_COACH_ENV": "local", "GOAL_COACH_PILOT": "00123456, 00123457\n00123458  # note"})
    pilot = PilotList(cfg.pilot_source)
    assert all(pilot.contains(i) for i in ("00123456", "00123457", "00123458")) and not pilot.contains("00000000")
