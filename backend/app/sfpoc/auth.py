"""Getting an access token for the named test user, by either flow, and nothing else.

- saml-keyvault: sign ONE SAML assertion with the Key Vault key for the configured test user, and post it to
  `/oauth/token`. `SamlMinter` refuses any other user: sf:poc never mints for anyone but the named test user
  (R98: the key could sign for anyone, so the harness doesn't let it). One attempt, no retry: repeated bad
  assertions can lock the test user or the OAuth client.
- ias: the person signs in (code + PKCE) or gives a token file; IAS exchanges it (ias_exchange.py).

Token, assertion and key never leave this module except as the bearer on SuccessFactors calls.
"""

from __future__ import annotations

import base64
import time
import webbrowser
from collections.abc import Callable
from dataclasses import dataclass

import httpx

from ..connectors.errors import ConnectorConfigError, ConnectorError, Unavailable
from ..connectors.successfactors import odata
from ..connectors.successfactors.ias_exchange import ExchangedToken, IasClient, check_subject, exchange, jwt_claims, load_private_key
from ..connectors.successfactors.signing import SigningError, SigningKey
from ..connectors.successfactors.token import GRANT, build_assertion, sign_assertion
from . import login
from .common import FAIL, OK, failed
from .config import PocConfig
from .evidence import Evidence
from .sfhttp import SfOData

NAME = "successfactors"
Add = Callable[[str, str, str], object]


class SamlMinter:
    """Mints a SAML-bearer token for the configured test user ONLY."""

    def __init__(self, cfg: PocConfig, key: SigningKey, http: httpx.Client, evidence: Evidence | None = None) -> None:
        assert cfg.token_flow == "saml-keyvault"
        self.cfg, self.key, self.http, self.evidence = cfg, key, http, evidence
        self.token_url = f"{cfg.sf_base_url}/oauth/token"

    def mint(self, user_id: str) -> tuple[str, float | None]:
        if user_id != self.cfg.user_id:
            raise ConnectorError(NAME, None, "user-not-allowed", "sf:poc mints a token only for the configured test user")
        if not odata.USER_ID.match(user_id):
            raise ConnectorError(NAME, None, "bad-user-id", "not a SuccessFactors user id")
        assertion = build_assertion(user_id=user_id, client_id=self.cfg.client_id, issuer=self.cfg.saml_issuer or "", audience=self.cfg.saml_audience or "", recipient=self.token_url)
        signed = sign_assertion(assertion, self.key)
        form = {"company_id": self.cfg.company_id, "client_id": self.cfg.client_id, "grant_type": GRANT, "assertion": base64.b64encode(signed).decode("ascii")}
        try:
            r = self.http.post(self.token_url, data=form, headers={"Accept": "application/json"})
        except httpx.HTTPError as e:
            raise Unavailable(NAME, None, "token-transport", type(e).__name__) from e
        if self.evidence is not None:
            self.evidence.record(r)
        if not r.is_success:
            try:
                code, _ = odata.error_code(r.json())
            except ValueError:
                code = "UNKNOWN"
            raise ConnectorError(NAME, r.status_code, code, "the token request was refused")
        try:
            body = r.json()
            token = body.get("access_token")
        except (ValueError, AttributeError):
            token, body = None, {}
        if not isinstance(token, str) or not token:
            raise ConnectorError(NAME, r.status_code, "no-token", "the token response had no access_token")
        exp = body.get("expires_in")
        return token, float(exp) if isinstance(exp, (int, float)) and not isinstance(exp, bool) else None


@dataclass
class Access:
    sf: SfOData
    ias: IasClient | None = None
    sign_in: Callable[[], str] | None = None  # a second browser sign-in (ias only), for --expect-refused
    ias_http: httpx.Client | None = None
    exchanged: ExchangedToken | None = None


def acquire(
    cfg: PocConfig,
    *,
    ias_http: httpx.Client | None,
    sf_http: httpx.Client,
    add: Add,
    evidence: Evidence | None = None,
    user_token_file: str | None = None,
    open_browser: login.OpenBrowser | None = None,
    announce: Callable[[str], None] = print,
    now: Callable[[], float] = time.time,
    signing_key: SigningKey | None = None,
    assertion_token: str = "id",
) -> Access | None:
    """Runs the token steps, adding one result each. None when a step failed (the caller stops)."""
    if cfg.token_flow == "saml-keyvault":
        return _acquire_saml(cfg, sf_http, add, evidence, signing_key)
    assert ias_http is not None
    return _acquire_ias(cfg, ias_http, sf_http, add, evidence, user_token_file, open_browser, announce, now, assertion_token)


def _acquire_saml(cfg: PocConfig, sf_http: httpx.Client, add: Add, evidence: Evidence | None, signing_key: SigningKey | None) -> Access | None:
    try:
        key = signing_key or _key_vault_key(cfg)
        key.check_certificate_matches()
    except (SigningError, ConnectorConfigError) as e:
        add("signing key", FAIL, str(e) if isinstance(e, ConnectorConfigError) else "the Key Vault key or certificate wasn't usable: " + type(e).__name__)
        return None
    except Exception as e:  # Key Vault / credential errors: the class only, never the message
        add("signing key", FAIL, "Key Vault: " + type(e).__name__)
        return None
    add("signing key", OK, "Key Vault key found; the certificate is its public half")
    try:
        token, expires_in = SamlMinter(cfg, key, sf_http, evidence).mint(cfg.user_id)
    except (ConnectorError, SigningError) as e:
        add("token", FAIL, failed(e))
        return None
    add("token", OK, "SAML token issued for the configured test user" + (f"; expires_in {expires_in:g} s" if expires_in is not None else "; no expires_in"))
    return Access(SfOData(sf_http, cfg.sf_base_url, token, evidence))


def _key_vault_key(cfg: PocConfig) -> SigningKey:
    from ..connectors.successfactors.keyvault import keyvault_signing_key

    try:
        cert = cfg.cert_path.read_bytes() if cfg.cert_path else b""
    except OSError as e:
        raise ConnectorConfigError("cert_path can't be read.") from e
    return keyvault_signing_key(cfg.keyvault_key_id or "", cert)


def _acquire_ias(cfg, ias_http, sf_http, add, evidence, user_token_file, open_browser, announce, now, assertion_token) -> Access | None:
    kind = "access_token" if assertion_token == "access" else "id_token"
    try:
        ias = IasClient(cfg.ias_url or "", cfg.client_id, load_private_key(cfg.private_key_path, "private_key_path"), cfg.dependency_name or "", cfg.key_id)
    except ConnectorConfigError as e:
        add("private key", FAIL, str(e))
        return None
    add("private key", OK, "read from file, RSA " + str(ias.key.key_size))

    def sign_in() -> str:
        login_client = cfg.login.client_id or cfg.client_id
        return login.sign_in(
            ias_http,
            ias_url=cfg.ias_url or "",
            client_id=login_client,
            port=cfg.login.port,
            scope=cfg.login.scope,
            open_browser=open_browser or webbrowser.open,
            confidential=ias if login_client == cfg.client_id else None,
            announce=announce,
            want=assertion_token,
        )

    try:
        if user_token_file:
            user_token = _read_token(user_token_file)
            how = f"read from the file you gave (used as the assertion: {kind})"
        else:
            user_token = sign_in()
            how = f"signed in in the browser (authorization code + PKCE); its {kind} is the assertion"
        left = jwt_claims(user_token).get("exp")
        add("user IAS token", OK, how + (f"; valid for another {int(left - now())} s" if isinstance(left, (int, float)) else "; no exp claim"))
    except (ConnectorError, ValueError, OSError) as e:
        add("user IAS token", FAIL, failed(e) if not isinstance(e, ValueError) else "that isn't a JWT")
        return None
    # The token must be for the person we are acting as (the same check the app makes), before IAS is called.
    try:
        check_subject(user_token, cfg.user_claim, cfg.user_id)
    except ConnectorError as e:
        add("token subject", FAIL, f"refused: {e.code}: the {kind}'s {cfg.user_claim!r} isn't {cfg.user_id!r} (user_id / --as). Nothing was exchanged")
        return None
    try:
        got = exchange(ias_http, ias, user_token, now=now)
    except (ConnectorError, Unavailable) as e:
        add("token exchange", FAIL, failed(e))
        return None
    try:
        check_subject(got.access_token, cfg.user_claim, cfg.user_id)
    except ConnectorError as e:
        add("token exchange", FAIL, f"refused: {e.code}: IAS issued a token whose {cfg.user_claim!r} isn't {cfg.user_id!r}. Not used")
        return None
    add("token exchange", OK, f"IAS issued a JWT access token for the SuccessFactors dependency, naming {cfg.user_id!r} in {cfg.user_claim!r}")
    add("token lifetime", OK, lifetime(got))
    return Access(SfOData(sf_http, cfg.sf_base_url, got.access_token, evidence), ias, sign_in, ias_http, got)


def _read_token(path: str) -> str:
    with open(path, encoding="utf-8") as f:
        token = f.read().strip()
    if not token:
        raise ValueError("empty")
    jwt_claims(token)
    return token


def lifetime(got: ExchangedToken) -> str:
    parts = [f"expires_in {got.expires_in:g} s" if got.expires_in is not None else "no expires_in"]
    parts.append(f"JWT exp-iat {got.jwt_lifetime_s:g} s" if got.jwt_lifetime_s is not None else "JWT has no exp/iat")
    return "; ".join(parts)
