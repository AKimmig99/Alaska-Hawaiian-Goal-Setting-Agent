"""IAS principal propagation, the wire part: trade the signed-in person's IAS token for a token that
SuccessFactors accepts (Track 1, phase A; docs/token-flow reading in the vault note "How the app gets
a per-user SuccessFactors token").

    POST <IAS tenant>/oauth2/token          (application/x-www-form-urlencoded)
      grant_type            urn:ietf:params:oauth:grant-type:jwt-bearer
      assertion             the person's IAS-issued token (their id_token)
      resource              urn:sap:identity:application:provider:name:<dependency name>
      client_id             the app's IAS client
      client_assertion_type urn:ietf:params:oauth:client-assertion-type:jwt-bearer
      client_assertion      a JWT the app signs with its private key (private-key JWT)

The app authenticates with a private key read from a file, never a client secret. The answer must be
a JWT access token (Alaska sets Access Token Format = JWT on the client; IAS defaults to opaque for
this grant). It is used as `Authorization: Bearer` against SuccessFactors OData.

Nothing here logs or raises with a token, an assertion, a key or the server's free text: errors carry
a class and an OAuth error code from a fixed list (RFC 6749 section 5.2, plus "unknown").

Everything about the shape of IAS's request and reply is *our reading of SAP's docs* (see the
"to confirm" list in docs/sf-auth/ias.md): the fake IAS only proves
we match that reading.
"""

from __future__ import annotations

import base64
import json
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from ..errors import ConnectorConfigError, ConnectorError, Unavailable

NAME = "successfactors"
JWT_BEARER = "urn:ietf:params:oauth:grant-type:jwt-bearer"
CLIENT_ASSERTION_TYPE = "urn:ietf:params:oauth:client-assertion-type:jwt-bearer"
RESOURCE_PREFIX = "urn:sap:identity:application:provider:name:"
CLIENT_ASSERTION_LIFETIME_S = 60
CLIENT_ASSERTION_SKEW_S = 5  # nbf = iat - this, for a little clock skew
# Which claim names the SuccessFactors user, in the person's id_token and in the exchanged access token.
# UNCONFIRMED (docs/sf-auth/ias.md): IAS's `sub` is its own user id unless the application's Subject Name
# Identifier is set to the login name; `login_name` is our reading. Set SF_IAS_USER_CLAIM to change it.
DEFAULT_USER_CLAIM = "login_name"
# The only server error codes we repeat (RFC 6749 5.2, RFC 8707). Anything else becomes "unknown".
OAUTH_ERRORS = frozenset(
    {"invalid_request", "invalid_client", "invalid_grant", "unauthorized_client", "unsupported_grant_type", "invalid_scope", "invalid_target", "access_denied", "server_error", "temporarily_unavailable"}
)


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def b64url_decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def load_private_key(path: Path | None, var: str = "the IAS private key path") -> rsa.RSAPrivateKey:
    """Reads an unencrypted RSA private key (PEM) from a file. Messages name the setting, never the
    file's content."""
    try:
        assert path is not None
        key = serialization.load_pem_private_key(path.read_bytes(), password=None)
    except (OSError, AssertionError, ValueError, TypeError) as e:
        raise ConnectorConfigError(f"{var} can't be read as an unencrypted PEM private key.") from e
    if not isinstance(key, rsa.RSAPrivateKey) or key.key_size < 2048:
        raise ConnectorConfigError(f"{var} must be an RSA key of at least 2048 bits.")
    return key


@dataclass(frozen=True)
class IasClient:
    """The app's IAS client and the SuccessFactors dependency to ask a token for."""

    tenant_url: str  # https://<tenant>.accounts.ondemand.com : also the issuer and the client assertion's audience
    client_id: str = field(repr=False)
    key: rsa.RSAPrivateKey = field(repr=False)
    dependency_name: str
    key_id: str | None = None  # `kid` header, if the key is registered in IAS under one

    @property
    def token_url(self) -> str:
        return f"{self.tenant_url.rstrip('/')}/oauth2/token"

    @property
    def resource(self) -> str:
        return RESOURCE_PREFIX + self.dependency_name


def sign_jwt(key: rsa.RSAPrivateKey, claims: dict, key_id: str | None = None) -> str:
    """A compact RS256 JWT. RS256 only: IAS documents no other algorithm for this."""
    header = {"alg": "RS256", "typ": "JWT", **({"kid": key_id} if key_id else {})}
    signing_input = f"{b64url(json.dumps(header, separators=(',', ':')).encode())}.{b64url(json.dumps(claims, separators=(',', ':')).encode())}"
    signature = key.sign(signing_input.encode("ascii"), padding.PKCS1v15(), hashes.SHA256())
    return f"{signing_input}.{b64url(signature)}"


def client_assertion(ias: IasClient, now: Callable[[], float] = time.time) -> str:
    """Private-key JWT (RFC 7523 / OIDC Core 9): iss = sub = the client, aud = the token endpoint, short
    lifetime, a fresh jti every time. SAP's IAS pages say nothing we could find about this aud (they cover
    the user assertion's); the token endpoint is the OIDC default. To confirm: docs/sf-auth/ias.md."""
    iat = int(now())
    claims = {"iss": ias.client_id, "sub": ias.client_id, "aud": ias.token_url, "jti": uuid.uuid4().hex, "iat": iat, "nbf": iat - CLIENT_ASSERTION_SKEW_S, "exp": iat + CLIENT_ASSERTION_LIFETIME_S}
    return sign_jwt(ias.key, claims, ias.key_id)


def jwt_claims(token: str) -> dict:
    """The payload of a JWT, unverified (SuccessFactors verifies it, not us). ValueError if it isn't one."""
    parts = token.split(".")
    if len(parts) != 3 or not all(parts):
        raise ValueError("not a JWT")
    try:
        header = json.loads(b64url_decode(parts[0]))
        claims = json.loads(b64url_decode(parts[1]))
    except ValueError as e:
        raise ValueError("not a JWT") from e
    if not isinstance(header, dict) or not isinstance(claims, dict):
        raise ValueError("not a JWT")
    return claims


def check_subject(token: str, claim: str, expected_user: str) -> None:
    """Refuses (ConnectorError `subject_mismatch`) unless the JWT's `claim` is exactly `expected_user`. A
    missing claim fails too: a token we can't tie to the signed-in person is never used. Never echoes either value."""
    try:
        got = jwt_claims(token).get(claim)
    except ValueError:
        got = None
    if got != expected_user:
        raise ConnectorError(NAME, None, "subject_mismatch", "the token doesn't name the signed-in person")


@dataclass(frozen=True)
class ExchangedToken:
    access_token: str = field(repr=False)
    expires_in: float | None  # `expires_in` as IAS said it, seconds
    jwt_lifetime_s: float | None  # exp - iat from the token's own claims, if it carries both
    lifetime_s: float | None  # what to trust: the shorter of the two, from now

    def __repr__(self) -> str:  # never the token
        return f"ExchangedToken(expires_in={self.expires_in}, lifetime_s={self.lifetime_s})"


def _number(value: object) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def exchange(http: httpx.Client, ias: IasClient, user_token: str, *, now: Callable[[], float] = time.time) -> ExchangedToken:
    """One jwt-bearer call. Raises ConnectorError (a refusal: `code` is an OAuth error code, or
    `not-jwt`, `no-token`, `bad-token-type`) or Unavailable (transport, timeout, 5xx)."""
    form = {
        "grant_type": JWT_BEARER,
        "assertion": user_token,
        "resource": ias.resource,
        "client_id": ias.client_id,
        "client_assertion_type": CLIENT_ASSERTION_TYPE,
        "client_assertion": client_assertion(ias, now),
    }
    try:
        r = http.post(ias.token_url, data=form, headers={"Accept": "application/json"})
    except httpx.TimeoutException as e:
        raise Unavailable(NAME, None, "token-timeout", "the IAS token request timed out") from e
    except httpx.HTTPError as e:
        raise Unavailable(NAME, None, "token-transport", type(e).__name__) from e
    if r.status_code >= 500:
        raise Unavailable(NAME, r.status_code, "token-server-error", "IAS returned an error")
    try:
        body = r.json()
    except ValueError:
        body = None
    if not r.is_success:
        code = body.get("error") if isinstance(body, dict) else None
        raise ConnectorError(NAME, r.status_code, code if code in OAUTH_ERRORS else "unknown", "IAS refused the token exchange")
    token = body.get("access_token") if isinstance(body, dict) else None
    if not isinstance(token, str) or not token:
        raise ConnectorError(NAME, r.status_code, "no-token", "the IAS reply had no access_token")
    if str(body.get("token_type", "")).lower() != "bearer":
        raise ConnectorError(NAME, r.status_code, "bad-token-type", "the IAS reply's token_type isn't Bearer")
    try:
        claims = jwt_claims(token)
    except ValueError:
        # IAS hands out opaque tokens for jwt-bearer unless the client's Access Token Format is JWT.
        raise ConnectorError(NAME, r.status_code, "not-jwt", "the access token isn't a JWT: set Access Token Format = JWT on the IAS client") from None
    expires_in = _number(body.get("expires_in"))
    exp, iat = _number(claims.get("exp")), _number(claims.get("iat"))
    jwt_lifetime = exp - iat if exp is not None and iat is not None else None
    left = [v for v in (expires_in, exp - now() if exp is not None else None) if v is not None]
    return ExchangedToken(token, expires_in, jwt_lifetime, max(0.0, min(left)) if left else None)
