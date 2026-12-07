"""An in-process fake of SAP Cloud Identity Services (IAS), for tests, mock mode and `sf:poc --fake`.

It is a small server, not canned replies. It enforces the request shapes we read in SAP's docs and
refuses anything else, so a test that passes proves we send what we think SAP documents, no more:

- GET  /oauth2/authorize   authorization code + PKCE (S256): redirects to redirect_uri with code, state.
- POST /oauth2/token       form-encoded, with
    grant_type=authorization_code   -> access_token + id_token (both JWTs signed by this IAS)
    grant_type=jwt-bearer           -> a JWT access token for `resource`, for the person in `assertion`.
  A confidential client authenticates with a private-key JWT (client_assertion); a client with no
  registered key is a public one (PKCE only). Client assertions can't be replayed (jti).
- Errors are RFC 6749 section 5.2 bodies: {"error": "invalid_grant", "error_description": "..."}.

TODO(real IAS): adjust once a real IAS response has been seen. In particular the jwt-bearer `assertion`: the SF API
guide uses the person's id_token, SAP KBA 3532791 the IAS access_token. We accept EITHER (a JWT this IAS signed,
unexpired, with aud = the exchanging client) because we don't know which IAS wants: `sf:poc --assertion-token id|access`. Everything below is our reading, not
observed behaviour: the error codes for each failure (including the one for a user outside the pilot
group: we make it invalid_grant), the client assertion's `aud` (we accept only the token endpoint URL:
SAP's pages we could read are silent), the person's id_token `aud` for the exchange (SAP says: the
requesting client's id, so we require exactly that), which claim names the SuccessFactors user (we use
`login_name`, in both tokens), the other claims of the access token, whether `expires_in` and `exp` agree, how an IAS user maps to a
SuccessFactors user id, and the refresh-token and `max_exchange_period` behaviour (not modelled).
"""

from __future__ import annotations

import hashlib
import json
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from .ias_exchange import CLIENT_ASSERTION_TYPE, JWT_BEARER, RESOURCE_PREFIX, b64url, b64url_decode, jwt_claims, sign_jwt

CODE_GRANT = "authorization_code"


@dataclass
class FakeIasClient:
    """A client registered in the fake IAS. `public_key` set = confidential (private-key JWT)."""

    client_id: str
    public_key: rsa.RSAPublicKey | None = None
    redirect_uris: tuple[str, ...] = ()


def _oauth_error(status: int, code: str, why: str = "") -> httpx.Response:
    return httpx.Response(status, json={"error": code, "error_description": why or code})


class FakeIas:
    def __init__(
        self,
        *,
        tenant_url: str,
        clients: list[FakeIasClient],
        dependencies: set[str],
        users: dict[str, str],
        access_ttl_s: int = 3600,
        opaque_access_tokens: bool = False,
        non_pilot: set[str] | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        """`users` maps an IAS subject to a SuccessFactors user id. `opaque_access_tokens` makes the
        exchange answer with an opaque token, as IAS does unless Access Token Format = JWT. `non_pilot`:
        subjects who can sign in but whom the exchange refuses (the app is restricted to a pilot group)."""
        self.tenant_url = tenant_url.rstrip("/")
        self.clients = {c.client_id: c for c in clients}
        self.dependencies = set(dependencies)
        self.users = dict(users)
        self.access_ttl_s = access_ttl_s
        self.opaque_access_tokens = opaque_access_tokens
        self.non_pilot = set(non_pilot or ())
        self.opaque_login_access_token = False  # test hook: the sign-in's access token is opaque (Access Token Format not JWT)
        self.access_user_override: str | None = None  # test hook: the access token names this user instead
        self.clock = clock
        self._key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self._codes: dict[str, dict] = {}
        self._seen_jti: set[str] = set()
        self._faults: list[tuple[str, httpx.Response]] = []
        self.issued: dict[str, str] = {}  # access token -> SuccessFactors user id: what a fake SuccessFactors accepts
        self.requests: list[httpx.Request] = []

    # -- test hooks --------------------------------------------------------------------------

    def inject(self, path_contains: str, response: httpx.Response, times: int = 1) -> None:
        self._faults += [(path_contains, response)] * times

    def access_token_for(self, subject: str, client_id: str, ttl_s: int = 3600) -> str:
        """The (JWT) access token this IAS gave a person at sign-in. TODO(real IAS): its claims (aud, scope, the user claim) are unobserved."""
        now = int(self.clock())
        return sign_jwt(self._key, {"iss": self.tenant_url, "sub": subject, "login_name": self.users.get(subject, subject), "aud": client_id, "scope": "openid", "iat": now, "exp": now + ttl_s, "jti": uuid.uuid4().hex}, "fake-ias-1")

    def id_token_for(self, subject: str, client_id: str, ttl_s: int = 3600) -> str:
        """An id_token this IAS issued for `subject`: what a signed-in person holds."""
        now = int(self.clock())
        return sign_jwt(self._key, {"iss": self.tenant_url, "sub": subject, "login_name": self.users.get(subject, subject), "aud": client_id, "iat": now, "exp": now + ttl_s, "jti": uuid.uuid4().hex}, "fake-ias-1")

    # -- dispatch ----------------------------------------------------------------------------

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = urlsplit(str(request.url)).path
        for i, (needle, response) in enumerate(self._faults):
            if needle in path:
                del self._faults[i]
                return response
        if not str(request.url).startswith(self.tenant_url + "/"):
            return httpx.Response(404)
        if request.method == "GET" and path == "/oauth2/authorize":
            return self._authorize(request)
        if request.method == "POST" and path == "/oauth2/token":
            return self._token(request)
        return httpx.Response(404, json={"error": "not_found"})

    # -- authorization code + PKCE -----------------------------------------------------------

    def _authorize(self, request: httpx.Request) -> httpx.Response:
        q = dict(request.url.params)
        client = self.clients.get(q.get("client_id", ""))
        if client is None or q.get("redirect_uri") not in client.redirect_uris:
            return httpx.Response(400, json={"error": "invalid_request"})  # never redirect to an unregistered URI
        back = q["redirect_uri"]
        if q.get("response_type") != "code" or "openid" not in q.get("scope", "").split():
            return httpx.Response(302, headers={"Location": f"{back}?{urlencode({'error': 'invalid_request', 'state': q.get('state', '')})}"})
        if q.get("code_challenge_method") != "S256" or not q.get("code_challenge"):
            return httpx.Response(302, headers={"Location": f"{back}?{urlencode({'error': 'invalid_request', 'state': q.get('state', '')})}"})
        return httpx.Response(200, json={"login": "interactive", "client_id": client.client_id})  # a browser would show the login page here

    def complete_login(self, authorize_url: str, subject: str) -> str:
        """What the browser does after the person signs in: the redirect URL the CLI must catch."""
        q = dict(httpx.URL(authorize_url).params)
        if subject not in self.users and subject not in self.non_pilot:
            raise KeyError("unknown subject")
        code = uuid.uuid4().hex
        self._codes[code] = {"client_id": q["client_id"], "redirect_uri": q["redirect_uri"], "challenge": q["code_challenge"], "subject": subject, "nonce": q.get("nonce"), "at": self.clock()}
        return f"{q['redirect_uri']}?{urlencode({'code': code, 'state': q['state']})}"

    # -- token endpoint ----------------------------------------------------------------------

    def _token(self, request: httpx.Request) -> httpx.Response:
        if not request.headers.get("content-type", "").startswith("application/x-www-form-urlencoded"):
            return _oauth_error(400, "invalid_request", "the token endpoint takes application/x-www-form-urlencoded")
        form = {k: v[0] for k, v in parse_qs(request.content.decode(), keep_blank_values=True).items()}
        client = self.clients.get(form.get("client_id", ""))
        if client is None:
            return _oauth_error(401, "invalid_client", "unknown client")
        if (bad := self._authenticate(client, form)) is not None:
            return bad
        grant = form.get("grant_type")
        if grant == JWT_BEARER:
            return self._jwt_bearer(client, form)
        if grant == CODE_GRANT:
            return self._code(client, form)
        return _oauth_error(400, "unsupported_grant_type")

    def _authenticate(self, client: FakeIasClient, form: dict) -> httpx.Response | None:
        if "client_secret" in form:
            return _oauth_error(400, "invalid_request", "this client doesn't use a client secret")
        if client.public_key is None:
            return None if "client_assertion" not in form else _oauth_error(401, "invalid_client", "a public client sends no assertion")
        if form.get("client_assertion_type") != CLIENT_ASSERTION_TYPE or not form.get("client_assertion"):
            return _oauth_error(401, "invalid_client", "private_key_jwt required")
        claims = self._verify(form["client_assertion"], client.public_key)
        now = self.clock()
        if (
            claims is None
            or claims.get("iss") != client.client_id
            or claims.get("sub") != client.client_id
            or claims.get("aud") != f"{self.tenant_url}/oauth2/token"
            or not isinstance(claims.get("jti"), str)
            or not isinstance(claims.get("exp"), (int, float))
            or claims["exp"] <= now
            or claims["exp"] - claims.get("iat", now) > 300
        ):
            return _oauth_error(401, "invalid_client", "the client assertion was refused")
        if claims["jti"] in self._seen_jti:
            return _oauth_error(401, "invalid_client", "the client assertion was already used")
        self._seen_jti.add(claims["jti"])
        return None

    def _verify(self, token: str, public_key: rsa.RSAPublicKey) -> dict | None:
        try:
            head, body, sig = token.split(".")
            if json.loads(b64url_decode(head)).get("alg") != "RS256":
                return None
            public_key.verify(b64url_decode(sig), f"{head}.{body}".encode("ascii"), padding.PKCS1v15(), hashes.SHA256())
            return jwt_claims(token)
        except Exception:
            return None

    def _code(self, client: FakeIasClient, form: dict) -> httpx.Response:
        entry = self._codes.pop(form.get("code", ""), None)  # a code works once
        if entry is None or entry["client_id"] != client.client_id or entry["redirect_uri"] != form.get("redirect_uri") or self.clock() - entry["at"] > 60:
            return _oauth_error(400, "invalid_grant", "bad code")
        verifier = form.get("code_verifier", "")
        if b64url(hashlib.sha256(verifier.encode("ascii")).digest()) != entry["challenge"]:
            return _oauth_error(400, "invalid_grant", "PKCE check failed")
        now = int(self.clock())
        id_claims = {"iss": self.tenant_url, "sub": entry["subject"], "login_name": self.users.get(entry["subject"], entry["subject"]), "aud": client.client_id, "iat": now, "exp": now + 3600, "jti": uuid.uuid4().hex}
        if entry["nonce"]:
            id_claims["nonce"] = entry["nonce"]
        return httpx.Response(
            200,
            json={"token_type": "Bearer", "expires_in": 3600, "access_token": uuid.uuid4().hex if self.opaque_login_access_token else self.access_token_for(entry["subject"], client.client_id), "id_token": sign_jwt(self._key, id_claims, "fake-ias-1")},
        )

    def _jwt_bearer(self, client: FakeIasClient, form: dict) -> httpx.Response:
        if client.public_key is None:
            return _oauth_error(401, "invalid_client", "the exchange needs a confidential client")
        resource = form.get("resource", "")
        if not resource.startswith(RESOURCE_PREFIX) or resource[len(RESOURCE_PREFIX) :] not in self.dependencies:
            return _oauth_error(400, "invalid_target", "unknown resource")
        claims = self._verify(form.get("assertion", ""), self._key.public_key())
        now = self.clock()
        if (
            claims is None
            or claims.get("iss") != self.tenant_url
            or not isinstance(claims.get("exp"), (int, float))
            or claims["exp"] <= now
            or claims.get("aud") != client.client_id  # SAP: the requested application's client id
        ):
            return _oauth_error(400, "invalid_grant", "the assertion was refused")
        sf_user = self.users.get(str(claims.get("sub")))
        if sf_user is None or str(claims.get("sub")) in self.non_pilot:
            return _oauth_error(400, "invalid_grant", "no such user")
        iat = int(now)
        access_claims = {
            "iss": self.tenant_url,
            "sub": claims["sub"],
            "login_name": self.access_user_override or sf_user,
            "aud": resource[len(RESOURCE_PREFIX) :],
            "azp": client.client_id,
            "iat": iat,
            "exp": iat + self.access_ttl_s,
            "jti": uuid.uuid4().hex,
        }
        token = uuid.uuid4().hex if self.opaque_access_tokens else sign_jwt(self._key, access_claims, "fake-ias-1")
        self.issued[token] = sf_user
        return httpx.Response(200, json={"access_token": token, "token_type": "Bearer", "expires_in": self.access_ttl_s})

