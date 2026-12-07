"""Sign in, sign out and "who am I": the browser's whole contact with identity (LLD-01).

    GET  /api/auth/login?return_to=/path     redirect to the provider (authorization code + PKCE)
    GET  /api/auth/callback                  the provider's redirect back: code -> id_token -> a new server session
    POST /api/auth/logout                    end the server session and the SuccessFactors token cache
    GET  /api/me                             who is signed in (or that sign-in is off), and whether they are an admin

The browser holds one cookie, `__Host-goal_coach_session`: HttpOnly, Secure, SameSite=Lax, Path=/, no Domain, an
opaque random token and nothing else. Tokens never reach the browser and are not stored: the id_token is validated and dropped; the session keeps the user id and a display name. The session id is new at login (the
sign-in-in-progress cookie is deleted, and so is any session the request arrived with), so a session id set before
login is never the one used after it. Idle and absolute timeouts are config (signin.py) and are enforced on every read.
Errors are categories only; nothing here logs a token, code, verifier, state, nonce or claim.
"""

from __future__ import annotations

import hmac
import re
import secrets
from datetime import timezone
from urllib.parse import urlencode

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response

from .pilot import resolve_person
from .connectors.successfactors.provider import SfSession
from .oidc import OidcError, pkce_pair
from .server_sessions import ServerSession
from .signin import LOGIN_COOKIE, LOGIN_LIFETIME, SESSION_COOKIE, SignInConfig

auth_router = APIRouter(prefix="/api/auth", include_in_schema=False)  # browser redirects, not part of the coach API
me_router = APIRouter(prefix="/api", include_in_schema=False)

RETURN_TO = re.compile(r"^/(?!/)[A-Za-z0-9/_\-.~%?=&#:+,]*$")  # a path on this site: never a scheme, a host, `//` or a backslash
NO_STORE = {"Cache-Control": "no-store"}
NAME_MAX = 120


def _safe_return(value: str | None) -> str:
    return value if value and RETURN_TO.match(value) and ".." not in value else "/"


def _cookie(response: Response, name: str, value: str, max_age: int | None = None) -> None:
    response.set_cookie(name, value, max_age=max_age, path="/", secure=True, httponly=True, samesite="lax")  # `__Host-`: no Domain, Path=/


def _clear(response: Response, name: str) -> None:
    response.delete_cookie(name, path="/", secure=True, httponly=True, samesite="lax")


def _failed(code: str, response_cookies_to_clear: tuple[str, ...] = (LOGIN_COOKIE,)) -> RedirectResponse:
    response = RedirectResponse(f"/?{urlencode({'signin_error': code})}", status_code=302, headers=NO_STORE)
    for name in response_cookies_to_clear:
        _clear(response, name)
    return response


def current_session(request: Request) -> ServerSession | None:
    """The signed-in server session for this request's cookie, or None. Touches nothing but the idle clock."""
    cfg: SignInConfig | None = request.app.state.signin
    if cfg is None:
        return None
    return request.app.state.server_sessions.get(request.cookies.get(SESSION_COOKIE), "user", idle=cfg.idle, absolute=cfg.absolute)


def sf_session_of(session: ServerSession, cfg: SignInConfig) -> SfSession:
    """The SuccessFactors session for this sign-in: the signed-in person, this session's id, and the session's end
    (so a cached SuccessFactors token never outlives the sign-in)."""
    expires = (session.created_at + cfg.absolute).replace(tzinfo=timezone.utc).timestamp()
    return SfSession(user_id=session.subject or "", session_id=session.id, expires_at=expires)


@auth_router.get("/login")
def login(request: Request, return_to: str | None = None) -> Response:
    cfg: SignInConfig | None = request.app.state.signin
    if cfg is None:
        return JSONResponse({"detail": "Sign-in isn't configured."}, status_code=404)
    oidc = request.app.state.oidc
    sessions = request.app.state.server_sessions
    state, nonce = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
    verifier, challenge = pkce_pair()
    try:
        target = oidc.authorization_url(state, nonce, challenge)
    except OidcError:
        return JSONResponse({"detail": "Sign-in is unavailable. Try again shortly."}, status_code=503, headers=NO_STORE)
    if secrets.randbelow(20) == 0:  # housekeeping: expired sign-ins and sessions (each unauthenticated hit here writes a row)
        sessions.purge("login", idle=LOGIN_LIFETIME, absolute=LOGIN_LIFETIME)
        sessions.purge("user", idle=cfg.idle, absolute=cfg.absolute)
    token = sessions.create("login", None, {"state": state, "nonce": nonce, "verifier": verifier, "return_to": _safe_return(return_to)})
    response = RedirectResponse(target, status_code=302, headers=NO_STORE)
    _cookie(response, LOGIN_COOKIE, token, max_age=int(LOGIN_LIFETIME.total_seconds()))
    return response


@auth_router.get("/callback")
def callback(request: Request, code: str | None = None, state: str | None = None, error: str | None = None) -> Response:
    cfg: SignInConfig | None = request.app.state.signin
    if cfg is None:
        return JSONResponse({"detail": "Sign-in isn't configured."}, status_code=404)
    sessions, oidc = request.app.state.server_sessions, request.app.state.oidc
    login_token = request.cookies.get(LOGIN_COOKIE)
    pending = sessions.get(login_token, "login", idle=LOGIN_LIFETIME, absolute=LOGIN_LIFETIME)
    sessions.delete(login_token)  # single use, whatever happens next
    old_session = request.cookies.get(SESSION_COOKIE)
    if pending is None or not state or not hmac.compare_digest(state, str(pending.data.get("state", ""))):
        return _failed("state")
    if error or not code:
        return _failed("provider")
    try:
        id_token = oidc.exchange_code(code, pending.data["verifier"])
        claims = oidc.validate_id_token(id_token, pending.data["nonce"])
    except OidcError as e:
        return _failed("token" if e.code in ("token", "discovery", "jwks") else "id_token")
    user_id = claims.get(cfg.user_id_claim)
    if not isinstance(user_id, str) or not user_id.strip():
        return _failed("no_user_id")  # the provider isn't sending the PeopleSoft id: nothing to act as
    name = claims.get(cfg.name_claim)
    if resolve_person(cfg, request.app.state.pilot, user_id, name if isinstance(name, str) else None) is None:
        return _failed("not_in_pilot")  # signed in at the provider, but not on the pilot list (app/pilot.py)
    groups = claims.get(cfg.groups_claim)
    groups = [groups] if isinstance(groups, str) else groups if isinstance(groups, list) else []
    data = {"name": name[:NAME_MAX] if isinstance(name, str) else None}  # display only: no token and no other claim is kept
    if cfg.admin_group and cfg.admin_group in groups:
        data["admin"] = True  # a yes/no decided at sign-in from the group claim; the claim itself is not kept
    sessions.delete(old_session)  # rotation: the session id used before login is gone, a new one is made
    token = sessions.create("user", user_id, data)
    response = RedirectResponse(pending.data.get("return_to") or "/", status_code=302, headers=NO_STORE)
    _clear(response, LOGIN_COOKIE)
    _cookie(response, SESSION_COOKIE, token)  # a session cookie: the server enforces the timeouts
    return response


@auth_router.post("/logout")
def logout(request: Request) -> Response:
    """Ends the server session and the SuccessFactors token cache; always 200 and always clears the cookie."""
    cfg: SignInConfig | None = request.app.state.signin
    if cfg is None:
        return JSONResponse({"detail": "Sign-in isn't configured."}, status_code=404)
    token = request.cookies.get(SESSION_COOKIE)
    session = current_session(request)
    end_url = None
    if session is not None:
        request.app.state.connectors.sf.end_session(session.id)  # drops this session's SuccessFactors tokens (end_session)
        end_url = request.app.state.oidc.end_session_url()
    request.app.state.server_sessions.delete(token)
    response = JSONResponse({"endSessionUrl": end_url}, headers=NO_STORE)
    _clear(response, SESSION_COOKIE)
    return response


@me_router.get("/me")
def me(request: Request) -> Response:
    cfg: SignInConfig | None = request.app.state.signin
    if cfg is None:
        return JSONResponse({"signInConfigured": False, "authenticated": False, "userId": None, "name": None, "admin": False}, headers=NO_STORE)
    session = current_session(request)
    # admin: a member of GOAL_COACH_ADMIN_GROUP (decided at sign-in), and only while that group is configured, so the
    # browser shows the admin screen only where /api/admin exists. Display only: the admin routes check it themselves.
    admin = bool(session is not None and cfg.admin_group and session.data.get("admin"))
    return JSONResponse(
        {
            "signInConfigured": True,
            "authenticated": session is not None,
            "userId": session.subject if session else None,
            "name": session.data.get("name") if session else None,
            "admin": admin,
        },
        headers=NO_STORE,
    )
