"""A generic OpenID Connect relying party for the backend-for-frontend, driven by discovery.

Authorization code flow with PKCE (S256), `state` and `nonce`; the client authenticates to the token endpoint
with a private-key JWT (RFC 7523) signed by a key read from a file. The id_token is validated properly: signature
against the provider's JWKS, algorithm from an allow-list (never none or HMAC), issuer, audience, expiry, issued-at
and nonce. Tokens never leave this process: callers get claims; no token is stored or sent to the browser. Nothing here logs: an OidcError carries a category, never a token, code, verifier or claim.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import time
import uuid
from collections.abc import Callable
from typing import Any
from urllib.parse import urlencode

import httpx
import jwt
from cryptography.hazmat.primitives import serialization

from .signin import SignInConfig

DISCOVERY_TTL_S = 3600
JWKS_REFETCH_MIN_S = 60
ASSERTION_LIFETIME_S = 60
LEEWAY_S = 60


class OidcError(Exception):
    """A sign-in step failed. `code` is a category (`discovery`, `token`, `id_token`, `nonce`, ...); never any content."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def pkce_pair() -> tuple[str, str]:
    """(code_verifier, S256 code_challenge)."""
    verifier = secrets.token_urlsafe(48)
    return verifier, base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()


def load_client_key(pem: str | bytes | None) -> Any:
    """The private key for the client assertion, from its PEM text (read through secret_files). Never logged."""
    try:
        return serialization.load_pem_private_key(pem.encode() if isinstance(pem, str) else pem, password=None)
    except (ValueError, TypeError, AttributeError):
        raise OidcError("client_key") from None


class OidcClient:
    def __init__(self, cfg: SignInConfig, http: httpx.Client, client_key: Any, clock: Callable[[], float] = time.time) -> None:
        self.cfg, self.http, self._key, self._clock = cfg, http, client_key, clock
        self._discovery: tuple[dict, float] | None = None
        self._jwks: tuple[dict, float] | None = None

    # -- discovery ---------------------------------------------------------------------------------------

    def discovery(self) -> dict:
        now = self._clock()
        if self._discovery and now - self._discovery[1] < DISCOVERY_TTL_S:
            return self._discovery[0]
        try:
            r = self.http.get(f"{self.cfg.issuer}/.well-known/openid-configuration")
            r.raise_for_status()
            doc = r.json()
        except (httpx.HTTPError, ValueError):
            raise OidcError("discovery") from None
        if not isinstance(doc, dict) or doc.get("issuer") != self.cfg.issuer:
            raise OidcError("discovery")  # the document must name the issuer it was fetched for
        for name in ("authorization_endpoint", "token_endpoint", "jwks_uri"):
            value = doc.get(name)
            if not isinstance(value, str) or not (value.startswith("https://") or (self.cfg.mock and value.startswith("http"))):
                raise OidcError("discovery")
        self._discovery = (doc, now)
        return doc

    def _signing_keys(self, *, refetch: bool = False) -> dict:
        now = self._clock()
        if self._jwks and not refetch and now - self._jwks[1] < DISCOVERY_TTL_S:
            return self._jwks[0]
        if refetch and self._jwks and now - self._jwks[1] < JWKS_REFETCH_MIN_S:
            return self._jwks[0]  # an unknown kid can't make this a request amplifier
        try:
            r = self.http.get(self.discovery()["jwks_uri"])
            r.raise_for_status()
            keys = {k["kid"]: k for k in r.json()["keys"] if "kid" in k and k.get("use", "sig") == "sig"}
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            raise OidcError("jwks") from None
        self._jwks = (keys, now)
        return keys

    # -- the authorization request ------------------------------------------------------------------------

    def authorization_url(self, state: str, nonce: str, code_challenge: str) -> str:
        query = {
            "response_type": "code", "client_id": self.cfg.client_id, "redirect_uri": self.cfg.redirect_uri,
            "scope": " ".join(self.cfg.scopes), "state": state, "nonce": nonce,
            "code_challenge": code_challenge, "code_challenge_method": "S256",
        }  # fmt: skip
        return f"{self.discovery()['authorization_endpoint']}?{urlencode(query)}"

    # -- the token request ---------------------------------------------------------------------------------

    def client_assertion(self) -> str:
        """The private-key JWT that authenticates this client (RFC 7523): iss = sub = client id, a fresh jti, a 60 s life."""
        now = int(self._clock())
        audience = self.cfg.client_assertion_audience or self.discovery()["token_endpoint"]
        claims = {"iss": self.cfg.client_id, "sub": self.cfg.client_id, "aud": audience, "jti": uuid.uuid4().hex, "iat": now, "exp": now + ASSERTION_LIFETIME_S}
        headers = {"kid": self.cfg.client_key_id} if self.cfg.client_key_id else None
        return jwt.encode(claims, self._key, algorithm=self.cfg.client_alg, headers=headers)

    def exchange_code(self, code: str, code_verifier: str) -> str:
        """Trade the authorization code for tokens; returns the id_token. The access and refresh tokens are not
        used by this app and are dropped here, so they can't be stored or logged by accident."""
        form = {
            "grant_type": "authorization_code", "code": code, "redirect_uri": self.cfg.redirect_uri, "code_verifier": code_verifier,
            "client_id": self.cfg.client_id,
            "client_assertion_type": "urn:ietf:params:oauth:client-assertion-type:jwt-bearer", "client_assertion": self.client_assertion(),
        }  # fmt: skip
        try:
            r = self.http.post(self.discovery()["token_endpoint"], data=form, headers={"Accept": "application/json"})
            body = r.json() if r.status_code == 200 else None
        except (httpx.HTTPError, ValueError):
            raise OidcError("token") from None
        id_token = body.get("id_token") if isinstance(body, dict) else None
        if not isinstance(id_token, str) or not id_token:
            raise OidcError("token")
        return id_token

    # -- the id_token --------------------------------------------------------------------------------------

    def validate_id_token(self, id_token: str, nonce: str) -> dict[str, Any]:
        """The id_token's claims, after checking signature, algorithm, issuer, audience, expiry, issued-at and nonce."""
        try:
            header = jwt.get_unverified_header(id_token)
        except jwt.PyJWTError:
            raise OidcError("id_token") from None
        alg, kid = header.get("alg"), header.get("kid")
        if alg not in self.cfg.id_token_algs or not isinstance(kid, str):
            raise OidcError("id_token")
        keys = self._signing_keys()
        jwk = keys.get(kid) or self._signing_keys(refetch=True).get(kid)
        if jwk is None:
            raise OidcError("id_token")
        try:
            claims = jwt.decode(
                id_token, jwt.PyJWK.from_dict(jwk).key, algorithms=[alg], audience=self.cfg.client_id, issuer=self.cfg.issuer,
                options={"require": ["exp", "iat", "iss", "aud", "sub"]}, leeway=LEEWAY_S,
            )  # fmt: skip
        except jwt.PyJWTError:
            raise OidcError("id_token") from None
        audience = claims["aud"]
        if isinstance(audience, list) and len(audience) > 1 and claims.get("azp") != self.cfg.client_id:
            raise OidcError("id_token")
        if not hmac.compare_digest(str(claims.get("nonce", "")), nonce):
            raise OidcError("nonce")
        return claims

    # -- end_session ---------------------------------------------------------------------------------------

    def end_session_url(self) -> str | None:
        """Where to send the browser to end the provider's own session, or None when it has no end_session_endpoint.
        There is no `id_token_hint`: that would hand the id_token to the browser, and tokens stay on the server. The
        provider is told which client is signing out (`client_id`) and where to land afterwards."""
        try:
            endpoint = self.discovery().get("end_session_endpoint")
        except OidcError:
            return None
        if not isinstance(endpoint, str):
            return None
        query: dict[str, str] = {"client_id": self.cfg.client_id}
        if self.cfg.post_logout_redirect_uri:
            query["post_logout_redirect_uri"] = self.cfg.post_logout_redirect_uri
        return f"{endpoint}?{urlencode(query)}"
