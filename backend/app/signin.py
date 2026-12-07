"""Sign-in configuration (OIDC through a backend-for-frontend, LLD-01), read from the environment.

Sign-in is **configured** when OIDC_MODE is `live` or `mock`. When it is, the demo persona header is refused in
every mode (identity.py); when it isn't, the demo works exactly as before. There is no default issuer, client or
claim: PingFederate's values come from Alaska (see README, "Alaska values needed").

    OIDC_MODE                    off (default) | live | mock (local development and tests: an in-process provider, no network)
    OIDC_ISSUER                  https URL of PingFederate; discovery is `<issuer>/.well-known/openid-configuration`
    OIDC_CLIENT_ID               the client registered for this app
    OIDC_SCOPES                  space-separated, must include `openid` (default: openid profile)
    OIDC_REDIRECT_URI            https://<host>/api/auth/callback, as registered
    OIDC_USER_ID_CLAIM           the claim that carries the PeopleSoft / SuccessFactors user id (required; no default)
    OIDC_NAME_CLAIM              claim shown as the person's name (default: name; optional, display only)
    OIDC_CLIENT_KEY_FILE         path of the private key (PEM) for private_key_jwt client authentication. A secret, so it
                                 follows app/secret_files.py: the file form (OIDC_CLIENT_KEY_FILE) is the server form; the
                                 bare OIDC_CLIENT_KEY (the PEM text) is local only, refused in nonprod and production, warned
                                 about in demo, and setting both is refused
    OIDC_CLIENT_KEY_ID           `kid` of that key as registered at PingFederate (optional)
    OIDC_CLIENT_ALG              signing algorithm of the client assertion (default RS256; RS256, PS256 or ES256)
    OIDC_CLIENT_ASSERTION_AUDIENCE  `aud` of the client assertion (default: the token endpoint)
    OIDC_ID_TOKEN_ALGS           accepted id_token algorithms (default RS256 PS256 ES256; never none or HS*)
    OIDC_POST_LOGOUT_REDIRECT_URI  where the provider sends the browser after end_session (optional)
    GOAL_COACH_PILOT_FILE        path of the pilot allow-list: one PeopleSoft id per line (app/pilot.py). Required when
                                 OIDC_MODE=live. A mounted file, never git; same secret_files rules (a bare GOAL_COACH_PILOT,
                                 ids separated by newlines or commas, is local only; both set is refused)
    GOAL_COACH_ADMIN_GROUP       the PingFederate group whose members may lower the kill switch over HTTP (api/admin.py). Unset
                                 (the default): the endpoint does not exist (404). The group is read from the claim named by
                                 OIDC_GROUPS_CLAIM (default `groups`) at sign-in
    GOAL_COACH_SESSION_IDLE_MINUTES      sign out after this long without a request (default 30)
    GOAL_COACH_SESSION_ABSOLUTE_HOURS    sign out this long after sign-in, however busy (default 8)
    GOAL_COACH_ALLOWED_ORIGINS   extra origins (comma-separated) the CSRF Origin check accepts, besides the redirect URI's
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from urllib.parse import urlsplit

from .secret_files import SecretConfigError, read_secret

SESSION_COOKIE = "__Host-goal_coach_session"
LOGIN_COOKIE = "__Host-goal_coach_login"
CSRF_HEADER = "X-Goal-Coach-CSRF"
LOGIN_LIFETIME = timedelta(minutes=10)
CLIENT_ALGS = ("RS256", "PS256", "ES256")
ID_TOKEN_ALGS = ("RS256", "PS256", "ES256", "RS384", "RS512", "ES384", "ES512", "PS384", "PS512")
MOCK_ENVIRONMENTS = ("local", "demo")


class SignInConfigError(ValueError):
    """The sign-in settings are unusable. The message names the variable, never a value."""


@dataclass(frozen=True)
class SignInConfig:
    mode: str  # live | mock
    issuer: str
    client_id: str
    redirect_uri: str
    user_id_claim: str
    scopes: tuple[str, ...] = ("openid", "profile")
    name_claim: str = "name"
    client_key_pem: str | None = field(default=None, repr=False)  # the private key itself, read through secret_files; never printed
    client_key_id: str | None = None
    client_alg: str = "RS256"
    client_assertion_audience: str | None = None
    id_token_algs: tuple[str, ...] = ("RS256", "PS256", "ES256")
    post_logout_redirect_uri: str | None = None
    idle: timedelta = timedelta(minutes=30)
    absolute: timedelta = timedelta(hours=8)
    extra_origins: frozenset[str] = frozenset()
    pilot_source: dict[str, str] = field(default_factory=dict, repr=False)  # the GOAL_COACH_PILOT[_FILE] variables, for app/pilot.py
    admin_group: str | None = None
    groups_claim: str = "groups"
    environment: str = "local"  # GOAL_COACH_ENV: synthetic personas may sign in only in local and demo

    @property
    def mock(self) -> bool:
        return self.mode == "mock"

    @property
    def synthetic_ok(self) -> bool:
        """personas.yaml (synthetic people) may sign in here: local and demo only."""
        return self.environment in MOCK_ENVIRONMENTS

    @property
    def allowed_origins(self) -> frozenset[str]:
        """The origins a state-changing request may come from: the redirect URI's own origin, plus the configured extras."""
        return frozenset({origin_of(self.redirect_uri), *self.extra_origins})


def origin_of(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}".lower()


def _url(env: Mapping[str, str], name: str, *, https_only: bool) -> str:
    value = (env.get(name) or "").strip()
    parts = urlsplit(value)
    if not value or not parts.netloc or parts.scheme not in ("https", "http") or (https_only and parts.scheme != "https") or parts.fragment:
        raise SignInConfigError(f"{name} must be an {'https ' if https_only else ''}URL without a fragment.")
    return value.rstrip("/") if name == "OIDC_ISSUER" else value


def load_signin(env: Mapping[str, str] | None = None) -> SignInConfig | None:
    """The sign-in configuration, or None when sign-in isn't configured. Raises SignInConfigError (naming the variable)."""
    env = os.environ if env is None else env
    mode = (env.get("OIDC_MODE") or "off").strip().lower()
    if mode == "off":
        return None
    if mode not in ("live", "mock"):
        raise SignInConfigError("OIDC_MODE must be off, live or mock.")
    mock = mode == "mock"
    if mock and (env.get("GOAL_COACH_ENV") or "local").strip().lower() not in MOCK_ENVIRONMENTS:
        raise SignInConfigError("OIDC_MODE=mock is for local development and tests, not a server.")
    redirect_uri = _url(env, "OIDC_REDIRECT_URI", https_only=not mock)
    if mock:
        # The mock provider lives in this process, under the same origin as the app: its issuer, client and key are fixed.
        issuer, client_id, key_pem = origin_of(redirect_uri) + "/api/mock-idp", (env.get("OIDC_CLIENT_ID") or "goal-coach-mock").strip(), None
    else:
        issuer, client_id = _url(env, "OIDC_ISSUER", https_only=True), (env.get("OIDC_CLIENT_ID") or "").strip()
        try:
            key_pem = read_secret(env, "OIDC_CLIENT_KEY")
        except SecretConfigError as e:
            raise SignInConfigError(str(e)) from None
        if not client_id:
            raise SignInConfigError("OIDC_CLIENT_ID is required.")
        if not key_pem:
            raise SignInConfigError("OIDC_CLIENT_KEY_FILE is required (the private key for private_key_jwt, as a file path).")
    environment = (env.get("GOAL_COACH_ENV") or "local").strip().lower()
    pilot_source = {k: env[k] for k in ("GOAL_COACH_PILOT", "GOAL_COACH_PILOT_FILE", "GOAL_COACH_ENV") if (env.get(k) or "").strip()}
    try:
        pilot = read_secret(pilot_source, "GOAL_COACH_PILOT")
    except SecretConfigError as e:
        raise SignInConfigError(str(e)) from None
    if pilot is None and (not mock or environment not in MOCK_ENVIRONMENTS):
        raise SignInConfigError("GOAL_COACH_PILOT_FILE is required: the path of the pilot allow-list (one user id per line).")
    claim = (env.get("OIDC_USER_ID_CLAIM") or "").strip()
    if not claim:
        raise SignInConfigError("OIDC_USER_ID_CLAIM is required: the claim that carries the PeopleSoft / SuccessFactors user id.")
    scopes = tuple((env.get("OIDC_SCOPES") or "openid profile").split())
    if "openid" not in scopes:
        raise SignInConfigError("OIDC_SCOPES must include openid.")
    alg = (env.get("OIDC_CLIENT_ALG") or "RS256").strip()
    if alg not in CLIENT_ALGS:
        raise SignInConfigError(f"OIDC_CLIENT_ALG must be one of {', '.join(CLIENT_ALGS)}.")
    algs = tuple((env.get("OIDC_ID_TOKEN_ALGS") or "RS256 PS256 ES256").split())
    if not algs or any(a not in ID_TOKEN_ALGS for a in algs):
        raise SignInConfigError("OIDC_ID_TOKEN_ALGS must list asymmetric algorithms only (never none or HS*).")
    post_logout = (env.get("OIDC_POST_LOGOUT_REDIRECT_URI") or "").strip() or None
    if post_logout is not None:
        _url({"OIDC_POST_LOGOUT_REDIRECT_URI": post_logout}, "OIDC_POST_LOGOUT_REDIRECT_URI", https_only=not mock)
    try:
        idle = timedelta(minutes=float(env.get("GOAL_COACH_SESSION_IDLE_MINUTES") or 30))
        absolute = timedelta(hours=float(env.get("GOAL_COACH_SESSION_ABSOLUTE_HOURS") or 8))
    except ValueError:
        raise SignInConfigError("GOAL_COACH_SESSION_IDLE_MINUTES and GOAL_COACH_SESSION_ABSOLUTE_HOURS must be numbers.") from None
    if idle <= timedelta(0) or absolute <= timedelta(0) or idle > absolute:
        raise SignInConfigError("The idle timeout must be positive and no longer than the absolute timeout.")
    extras = frozenset(o.strip().lower().rstrip("/") for o in (env.get("GOAL_COACH_ALLOWED_ORIGINS") or "").split(",") if o.strip())
    return SignInConfig(
        mode=mode, issuer=issuer, client_id=client_id, redirect_uri=redirect_uri, user_id_claim=claim, scopes=scopes,
        name_claim=(env.get("OIDC_NAME_CLAIM") or "name").strip(), client_key_pem=key_pem,
        client_key_id=(env.get("OIDC_CLIENT_KEY_ID") or "").strip() or None, client_alg=alg,
        client_assertion_audience=(env.get("OIDC_CLIENT_ASSERTION_AUDIENCE") or "").strip() or None,
        id_token_algs=algs, post_logout_redirect_uri=post_logout, idle=idle, absolute=absolute, extra_origins=extras,
        pilot_source=pilot_source if pilot is not None else {}, environment=environment,
        admin_group=(env.get("GOAL_COACH_ADMIN_GROUP") or "").strip()[:200] or None, groups_claim=(env.get("OIDC_GROUPS_CLAIM") or "groups").strip(),
    )  # fmt: skip
