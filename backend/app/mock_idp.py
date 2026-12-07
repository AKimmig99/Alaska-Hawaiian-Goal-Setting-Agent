"""A mock OpenID Connect provider for local development and tests: in this process, no network.

It stands where PingFederate stands. The app talks to it over an `httpx.MockTransport` (discovery, JWKS, token) and
the browser is redirected to its `/api/mock-idp/authorize` page, which is served by the app itself under the same
origin. It checks what a real provider checks: the client id and redirect URI, PKCE (S256), a single-use code, and
the client assertion (signature by the app's key, issuer, subject, audience, expiry, no reused `jti`). Its users are
the personas in personas.yaml; the user-id claim carries the persona id, as PingFederate would carry the PeopleSoft id.
With GOAL_COACH_ADMIN_GROUP set, the picker also offers each persona "as admin": the id_token then carries that group in
OIDC_GROUPS_CLAIM, as PingFederate would for a member, so the admin kill switch can be shown locally.

Tests reach into it on purpose: `claims_for_next_token` overrides claims of the next id_token (a wrong nonce, an
expired token, a forged audience), `canary` plants a recognisable value in extra claims so a leak can be found.
"""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
import time
from collections.abc import Callable
from html import escape
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from jwt.algorithms import RSAAlgorithm

from .coach.personas import PERSONAS
from .signin import SignInConfig

KID = "mock-idp-key-1"


def _jwk(public_key) -> dict:
    return {**json.loads(RSAAlgorithm.to_jwk(public_key)), "kid": KID, "use": "sig", "alg": "RS256"}


class MockIdp:
    def __init__(self, cfg: SignInConfig, client_public_key, clock: Callable[[], float] = time.time) -> None:
        self.cfg, self.clock = cfg, clock
        self._client_public_key = client_public_key  # the app's key: what a registered client's key is
        self._key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self._codes: dict[str, dict] = {}
        self._seen_jti: set[str] = set()
        self.claims_for_next_token: dict[str, Any] = {}
        self.extra_claims: dict[str, Any] = {}
        self.ended: list[str] = []  # the client_id of each end_session request

    # -- the provider's own URLs ------------------------------------------------------------------------------

    @property
    def discovery_doc(self) -> dict:
        i = self.cfg.issuer
        return {
            "issuer": i, "authorization_endpoint": f"{i}/authorize", "token_endpoint": f"{i}/token", "jwks_uri": f"{i}/jwks",
            "end_session_endpoint": f"{i}/logout", "response_types_supported": ["code"], "subject_types_supported": ["public"],
            "id_token_signing_alg_values_supported": ["RS256"], "token_endpoint_auth_methods_supported": ["private_key_jwt"],
            "code_challenge_methods_supported": ["S256"],
        }  # fmt: skip

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self._handle)

    def _handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix(urlsplit(self.cfg.issuer).path)
        if request.method == "GET" and path == "/.well-known/openid-configuration":
            return httpx.Response(200, json=self.discovery_doc)
        if request.method == "GET" and path == "/jwks":
            return httpx.Response(200, json={"keys": [_jwk(self._key.public_key())]})
        if request.method == "POST" and path == "/token":
            return self._token(dict(parse_qs(request.content.decode(), keep_blank_values=True)))
        return httpx.Response(404, json={"error": "not_found"})

    # -- the browser-facing authorize step ----------------------------------------------------------------------

    def authorize(self, params: dict[str, str], login_as: str, admin: bool = False) -> str:
        """Check the request like a provider would, remember the code, and return the redirect back to the client."""
        if params.get("client_id") != self.cfg.client_id or params.get("redirect_uri") != self.cfg.redirect_uri:
            raise ValueError("unknown client or redirect_uri")  # a real provider shows an error page, never redirects
        if params.get("response_type") != "code" or params.get("code_challenge_method") != "S256" or not params.get("code_challenge") or "openid" not in params.get("scope", "").split():
            return f"{self.cfg.redirect_uri}?{urlencode({'error': 'invalid_request', 'state': params.get('state', '')})}"
        code = secrets.token_urlsafe(24)
        self._codes[code] = {"challenge": params["code_challenge"], "nonce": params.get("nonce", ""), "subject": login_as, "admin": admin, "at": self.clock()}
        return f"{self.cfg.redirect_uri}?{urlencode({'code': code, 'state': params.get('state', '')})}"

    def _token(self, form: dict[str, list[str]]) -> httpx.Response:
        one = lambda k: (form.get(k) or [""])[0]  # noqa: E731
        error = lambda e: httpx.Response(400, json={"error": e})  # noqa: E731
        if one("grant_type") != "authorization_code" or one("client_id") != self.cfg.client_id or one("redirect_uri") != self.cfg.redirect_uri:
            return error("invalid_request")
        try:
            assertion = jwt.decode(
                one("client_assertion"), self._client_public_key, algorithms=["RS256", "PS256", "ES256"], audience=self.discovery_doc["token_endpoint"],
                issuer=self.cfg.client_id, options={"require": ["exp", "iat", "jti", "sub"]},
            )  # fmt: skip
        except jwt.PyJWTError:
            return error("invalid_client")
        if assertion["sub"] != self.cfg.client_id or assertion["jti"] in self._seen_jti or one("client_assertion_type") != "urn:ietf:params:oauth:client-assertion-type:jwt-bearer":
            return error("invalid_client")
        self._seen_jti.add(assertion["jti"])
        grant = self._codes.pop(one("code"), None)  # single use: popped whether or not the rest checks out
        if grant is None:
            return error("invalid_grant")
        challenge = base64.urlsafe_b64encode(hashlib.sha256(one("code_verifier").encode()).digest()).rstrip(b"=").decode()
        if challenge != grant["challenge"]:
            return error("invalid_grant")
        now = int(self.clock())
        claims: dict[str, Any] = {
            "iss": self.cfg.issuer, "aud": self.cfg.client_id, "sub": f"sub-{grant['subject']}", "iat": now, "exp": now + 300, "nonce": grant["nonce"],
            self.cfg.user_id_claim: grant["subject"], self.cfg.name_claim: next((f"{p.first_name} {p.last_name}" for p in PERSONAS if p.id == grant["subject"]), grant["subject"]),
            **self.extra_claims,
        }  # fmt: skip
        if grant["admin"] and self.cfg.admin_group:
            claims[self.cfg.groups_claim] = [self.cfg.admin_group]
        claims.update(self.claims_for_next_token)
        self.claims_for_next_token = {}
        id_token = jwt.encode({k: v for k, v in claims.items() if v is not None}, self._key, algorithm="RS256", headers={"kid": KID})
        return httpx.Response(200, json={"token_type": "Bearer", "id_token": id_token, "access_token": secrets.token_urlsafe(24), "expires_in": 300})


def mock_idp_router(idp: MockIdp) -> APIRouter:
    """The browser-facing pages of the mock provider, mounted only in OIDC_MODE=mock."""
    router = APIRouter(prefix="/api/mock-idp", include_in_schema=False)

    @router.get("/authorize")
    def authorize_page(request: Request):
        params = dict(request.query_params)
        login_as = params.pop("login_as", None)
        admin = params.pop("as_admin", None) == "1"
        if login_as is None:  # a picker, like a provider's login page
            keep = urlencode(params)
            base = f"?{escape(keep + '&' if keep else '')}"

            def item(p) -> str:
                link = f'<a href="{base}login_as={escape(p.id)}">{escape(p.first_name)} {escape(p.last_name)} ({escape(p.id)})</a>'
                if idp.cfg.admin_group:
                    link += f' &middot; <a href="{base}login_as={escape(p.id)}&amp;as_admin=1">as admin</a>'
                return f"<li>{link}</li>"

            links = "".join(item(p) for p in PERSONAS)
            return HTMLResponse(f"<!doctype html><title>Mock sign-in</title><h1>Mock identity provider</h1><p>Local development only. Sign in as:</p><ul>{links}</ul>")
        try:
            return RedirectResponse(idp.authorize(params, login_as, admin), status_code=302)
        except ValueError:
            raise HTTPException(400, "Unknown client or redirect URI.") from None

    @router.get("/logout")
    def logout(request: Request):
        idp.ended.append(request.query_params.get("client_id", ""))  # which client signed out
        return RedirectResponse(request.query_params.get("post_logout_redirect_uri") or "/", status_code=302)

    return router
