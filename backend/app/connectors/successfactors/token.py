"""SuccessFactors SAML 2.0 bearer tokens (SF_TOKEN_FLOW=saml-keyvault; the mock uses it too).

`SamlBearerProvider` builds the assertion exactly as SAP's "Generating a SAML Assertion" lists it,
signs it (signing.py: Key Vault in live, a throwaway in-memory key in the mock) and exchanges it at
/oauth/token (grant saml2-bearer, company_id, client_id) for the person's token.

- NameID = the SuccessFactors user ID; Recipient = https://<api-server>/oauth/token; a non-empty
  Audience; a bearer SubjectConfirmation; valid for at most 10 minutes; an `api_key` attribute (the
  client id) and an Issuer. `/oauth/idp` is deprecated and never used.
- The token lasts 24 hours (expires_in 86399) and the same assertion returns the same token; the
  cache rules are in provider.py.
- This does not fix R98: whoever can call Key Vault `sign` can sign for any user.
- Only the web process builds this (CON18); the refresh job never imports this package.

The Issuer/Audience contradiction in the guide (p.26-27 vs p.259) is why both are configurable;
defaults follow the required-elements table. Verify against the test instance.
"""

from __future__ import annotations

import base64
import uuid
from datetime import datetime, timedelta, timezone
from functools import lru_cache

import httpx
from lxml import etree

from ..errors import ConnectorConfigError, ConnectorError, Unavailable
from . import odata
from .provider import SfSession, SuccessFactorsTokenProvider, TokenCache
from .signing import SigningError, SigningKey, sign_assertion

NAME = "successfactors"
SAML = "urn:oasis:names:tc:SAML:2.0:assertion"
DS = "http://www.w3.org/2000/09/xmldsig#"
GRANT = "urn:ietf:params:oauth:grant-type:saml2-bearer"
ASSERTION_LIFETIME_S = 300  # SAP: assertions usually expire in 5-10 minutes (p.258)
ASSERTION_CLOCK_SKEW_S = 60
MAX_ASSERTION_VALIDITY_S = 600  # NotBefore to NotOnOrAfter, at most 10 minutes
assert ASSERTION_LIFETIME_S + ASSERTION_CLOCK_SKEW_S <= MAX_ASSERTION_VALIDITY_S


def _iso(t: datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def build_assertion(*, user_id: str, client_id: str, issuer: str, audience: str, recipient: str, now: datetime | None = None) -> etree._Element:
    now = now or datetime.now(timezone.utc)
    if not recipient.startswith("https://") or not recipient.endswith("/oauth/token"):
        raise ValueError("Recipient must be https://<api-server>/oauth/token")
    if not audience.strip():
        raise ValueError("Audience must not be empty")
    not_after = _iso(now + timedelta(seconds=ASSERTION_LIFETIME_S))
    a = etree.Element(f"{{{SAML}}}Assertion", nsmap={"saml2": SAML}, ID=f"_{uuid.uuid4().hex}", IssueInstant=_iso(now), Version="2.0")
    etree.SubElement(a, f"{{{SAML}}}Issuer").text = issuer
    # Placeholder so the signature sits right after Issuer, where SAML schema expects it.
    etree.SubElement(a, f"{{{DS}}}Signature", nsmap={"ds": DS}, Id="placeholder")
    subject = etree.SubElement(a, f"{{{SAML}}}Subject")
    etree.SubElement(subject, f"{{{SAML}}}NameID", Format="urn:oasis:names:tc:SAML:1.1:nameid-format:unspecified").text = user_id
    sc = etree.SubElement(subject, f"{{{SAML}}}SubjectConfirmation", Method="urn:oasis:names:tc:SAML:2.0:cm:bearer")
    etree.SubElement(sc, f"{{{SAML}}}SubjectConfirmationData", NotOnOrAfter=not_after, Recipient=recipient)
    cond = etree.SubElement(a, f"{{{SAML}}}Conditions", NotBefore=_iso(now - timedelta(seconds=ASSERTION_CLOCK_SKEW_S)), NotOnOrAfter=not_after)
    etree.SubElement(etree.SubElement(cond, f"{{{SAML}}}AudienceRestriction"), f"{{{SAML}}}Audience").text = audience
    authn = etree.SubElement(a, f"{{{SAML}}}AuthnStatement", AuthnInstant=_iso(now), SessionIndex=f"_{uuid.uuid4().hex}")
    ctx = etree.SubElement(authn, f"{{{SAML}}}AuthnContext")
    etree.SubElement(ctx, f"{{{SAML}}}AuthnContextClassRef").text = "urn:oasis:names:tc:SAML:2.0:ac:classes:PasswordProtectedTransport"
    attrs = etree.SubElement(a, f"{{{SAML}}}AttributeStatement")
    attr = etree.SubElement(attrs, f"{{{SAML}}}Attribute", Name="api_key")
    etree.SubElement(attr, f"{{{SAML}}}AttributeValue").text = client_id
    return a


class SamlBearerProvider(SuccessFactorsTokenProvider):
    flow = "saml-keyvault"

    def __init__(
        self,
        http: httpx.Client,
        *,
        company_id: str,
        client_id: str,
        issuer: str,
        audience: str,
        token_url: str,
        key: SigningKey,
        mode: str,
        cache: TokenCache | None = None,
    ) -> None:
        super().__init__(mode=mode)
        if not audience.strip() or not issuer.strip():
            raise ConnectorConfigError("The SAML assertion needs a non-empty Issuer and Audience.")
        self.http = http
        self.company_id = company_id
        self.client_id = client_id
        self.issuer = issuer
        self.audience = audience
        self.token_url = token_url
        self.key = key
        self.cache = cache or TokenCache()

    def get_token(self, session: SfSession) -> str:
        if not odata.USER_ID.match(session.user_id):
            raise ConnectorError(NAME, None, "bad-user-id", "not a SuccessFactors user id")
        hit = self.cache.get(session)
        if hit:
            return hit
        token, expires_in = self._exchange(session.user_id)
        self.cache.put(session, token, expires_in)
        return token

    def invalidate(self, session: SfSession) -> None:
        self.cache.drop(session)

    def end_session(self, session_id: str) -> None:
        self.cache.end_session(session_id)

    def _exchange(self, user_id: str) -> tuple[str, float]:
        """One token exchange. Its span carries the outcome, the flow and the duration, nothing else."""
        with self.exchange_span() as sp:
            outcome = "error"
            try:
                assertion = build_assertion(user_id=user_id, client_id=self.client_id, issuer=self.issuer, audience=self.audience, recipient=self.token_url)
                signed = sign_assertion(assertion, self.key)
                form = {"company_id": self.company_id, "client_id": self.client_id, "grant_type": GRANT, "assertion": base64.b64encode(signed).decode("ascii")}
                try:
                    r = self.http.post(self.token_url, data=form)
                except httpx.HTTPError as e:
                    outcome = "unavailable"
                    raise Unavailable(NAME, None, "token-transport", type(e).__name__) from e
                if not r.is_success:
                    outcome = "refused"
                    try:
                        code, _ = odata.error_code(r.json())
                    except ValueError:
                        code = "UNKNOWN"
                    raise ConnectorError(NAME, r.status_code, code, "the token request was refused")
                body = r.json()
                token = body.get("access_token")
                if not token:
                    outcome = "no_token"
                    raise ConnectorError(NAME, r.status_code, "no-token", "the token response had no access_token")
                outcome = "issued"
                return str(token), float(body.get("expires_in") or 3600)
            except SigningError:
                outcome = "signing_error"
                raise
            finally:
                sp.set("app.token_outcome", outcome)


@lru_cache(maxsize=1)
def mock_signing_key() -> SigningKey:
    """A throwaway key and self-signed certificate for mock mode, made in memory at first use.

    The mock signs assertions with it and the fake SuccessFactors verifies them, so the real
    signing and token path runs in mock mode too. Never written to disk.
    """
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "goal-coach-mock")])
    now = datetime.now(timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=365))
        .sign(key, hashes.SHA256())
    )
    return SigningKey(
        key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()),
        cert.public_bytes(serialization.Encoding.PEM),
    )
