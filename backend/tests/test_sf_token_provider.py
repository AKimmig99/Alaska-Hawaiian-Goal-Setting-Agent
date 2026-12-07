"""Track 3: the SuccessFactorsTokenProvider interface, the Key Vault-signed SAML bearer provider, and
CON18. Everything runs offline: the HTTP layer is mocked, and Key Vault is a fake CryptographyClient
that signs with a local key and records what it was sent (a real Key Vault is proved separately, see
docs/sf-auth/keyvault-proof-log.txt).

None of this fixes R98: a caller who can ask Key Vault to sign can sign for any user.
"""

from __future__ import annotations

import re
import base64
import inspect
import os
import shutil
import sqlite3
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.asymmetric.utils import Prehashed
from cryptography.x509.oid import NameOID
from lxml import etree
from signxml import SignatureMethod, SigningRequest, XMLSigner, XMLVerifier, methods

from app.connectors import config, con18, refresh
from app.connectors.errors import ConnectorConfigError, ConnectorError
from app.connectors.successfactors import signing
from app.connectors.successfactors.provider import REFRESH_EARLY_S, IasPrincipalPropagationProvider, SfSession, TokenCache
from app.connectors.successfactors.signing import KeyVaultKey, LocalTestSigner, SigningError, SigningKey, sign_assertion
from app.connectors.successfactors.token import (
    DS,
    GRANT,
    MAX_ASSERTION_VALIDITY_S,
    SAML,
    SamlBearerProvider,
    build_assertion,
)
from app.connectors.successfactors.web import SuccessFactorsAccess
from sf_keys import live_sf_env, local_signing_key

BASE = "https://api-sf.test.invalid"
TOKEN_URL = f"{BASE}/oauth/token"
NS = {"s": SAML, "ds": DS}
BACKEND = Path(__file__).resolve().parents[1]


def assertion(**kw):
    args = dict(user_id="noor", client_id="api-key", issuer="goal-coach", audience="www.successfactors.com", recipient=TOKEN_URL)
    return build_assertion(**{**args, **kw})


def parse_dt(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


# -- signing: signxml with a custom key object ----------------------------------------------------


def test_signxml_signs_through_a_key_adapter_and_the_signature_is_what_sap_needs():
    key = local_signing_key()
    xml = sign_assertion(assertion(), key)
    root = etree.fromstring(xml)
    sig = root.find("ds:Signature", NS)
    assert [etree.QName(c).localname for c in root][:2] == ["Issuer", "Signature"]
    assert sig.find("ds:SignedInfo/ds:SignatureMethod", NS).get("Algorithm") == "http://www.w3.org/2001/04/xmldsig-more#rsa-sha256"
    assert sig.find("ds:SignedInfo/ds:CanonicalizationMethod", NS).get("Algorithm") == "http://www.w3.org/2001/10/xml-exc-c14n#"
    ref = sig.find("ds:SignedInfo/ds:Reference", NS)
    assert ref.find("ds:DigestMethod", NS).get("Algorithm") == "http://www.w3.org/2001/04/xmlenc#sha256"
    assert ref.get("URI") == f"#{root.get('ID')}"
    transforms = [t.get("Algorithm") for t in ref.findall("ds:Transforms/ds:Transform", NS)]
    assert transforms == ["http://www.w3.org/2000/09/xmldsig#enveloped-signature", "http://www.w3.org/2001/10/xml-exc-c14n#"]
    cert_b64 = sig.findtext("ds:KeyInfo/ds:X509Data/ds:X509Certificate", namespaces=NS)
    assert base64.b64decode(cert_b64) == x509.load_pem_x509_certificate(key.cert_pem).public_bytes(serialization.Encoding.DER)
    assert XMLVerifier().verify(xml, x509_cert=key.cert_pem).signed_xml.get("ID") == root.get("ID")


@pytest.mark.skipif(shutil.which("xmlsec1") is None, reason="xmlsec1 (brew install xmlsec1) is the independent verifier")
def test_xmlsec1_verifies_the_adapter_signed_assertion_and_rejects_a_tampered_one(tmp_path):
    key = local_signing_key()
    xml = sign_assertion(assertion(), key)
    (tmp_path / "a.xml").write_bytes(xml)
    (tmp_path / "bad.xml").write_bytes(xml.replace(b">noor<", b">arjun-batra<"))
    (tmp_path / "c.pem").write_bytes(key.cert_pem)
    cmd = ["xmlsec1", "--verify", "--trusted-pem", str(tmp_path / "c.pem"), "--id-attr:ID", "urn:oasis:names:tc:SAML:2.0:assertion:Assertion"]
    ok = subprocess.run([*cmd, str(tmp_path / "a.xml")], capture_output=True, text=True)
    assert ok.returncode == 0 and "Verification status: OK" in ok.stdout + ok.stderr
    bad = subprocess.run([*cmd, str(tmp_path / "bad.xml")], capture_output=True, text=True)
    assert bad.returncode != 0


def test_a_tampered_assertion_fails_verification():
    key = local_signing_key()
    xml = sign_assertion(assertion(), key)
    with pytest.raises(Exception):
        XMLVerifier().verify(xml.replace(b">noor<", b">arjun-batra<"), x509_cert=key.cert_pem)


def test_sha1_cannot_be_selected():
    key = local_signing_key()
    remote = key.key
    # signxml asked for rsa-sha1 through the remote key: refused (by signxml, and by our callback behind it).
    with pytest.raises(Exception):
        XMLSigner(method=methods.enveloped, signature_algorithm="rsa-sha1", digest_algorithm="sha1").sign(assertion(), key=remote.external_key(), cert=key.cert_pem)
    # The callback itself refuses every method but rsa-sha256 (SHA-1, SHA-512, PSS).
    for method in (SignatureMethod.RSA_SHA1, SignatureMethod.RSA_SHA512, SignatureMethod.SHA256_RSA_MGF1):
        with pytest.raises(SigningError):
            remote._on_request(SigningRequest(b"data", method))
    # The signing function has no algorithm to choose, and its output names no SHA-1 anywhere.
    assert set(inspect.signature(sign_assertion).parameters) == {"assertion", "key"}
    assert b"sha1" not in sign_assertion(assertion(), key).lower()


def test_a_self_signed_certificate_can_be_made_with_the_remote_key_alone():
    signer = LocalTestSigner()
    pem = signing.self_signed_certificate(signer, "goal-coach-sf", days=30)
    cert = x509.load_pem_x509_certificate(pem)
    assert cert.subject == cert.issuer and cert.public_key().public_numbers() == signer.public_key().public_numbers()
    signer.public_key().verify(cert.signature, cert.tbs_certificate_bytes, padding.PKCS1v15(), hashes.SHA256())
    SigningKey(signer, pem).check_certificate_matches()
    XMLVerifier().verify(sign_assertion(assertion(), SigningKey(signer, pem)), x509_cert=pem)


def test_the_remote_key_cannot_export_a_private_key():
    key = local_signing_key().key
    assert not isinstance(key, rsa.RSAPrivateKey)  # no ABC to break when cryptography adds a method
    assert not any(hasattr(key, n) for n in ("private_numbers", "private_bytes", "decrypt"))
    assert "BEGIN" not in repr(local_signing_key())


def test_local_test_signer_refuses_to_load_outside_tests():
    code = "from app.connectors.successfactors.signing import LocalTestSigner, SigningError\ntry:\n    LocalTestSigner()\nexcept SigningError as e:\n    print('refused:', e)\nelse:\n    raise SystemExit('loaded')"
    out = subprocess.run([sys.executable, "-I", "-c", f"import sys; sys.path.insert(0, {str(BACKEND)!r})\n{code}"], capture_output=True, text=True, timeout=60)
    assert out.returncode == 0 and "refused" in out.stdout, out.stderr


class FakeCryptographyClient:
    """Stands in for azure.keyvault.keys.crypto.CryptographyClient: signs with a local key, keeps its input."""

    def __init__(self) -> None:
        self.private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.calls: list[tuple[object, bytes]] = []

    def sign(self, algorithm, digest):
        self.calls.append((algorithm, digest))
        return SimpleNamespace(signature=self.private.sign(digest, padding.PKCS1v15(), Prehashed(hashes.SHA256())))


def test_key_vault_receives_exactly_sha256_of_the_signed_info_and_the_signature_verifies():
    """The contract with Key Vault: sign(RS256, sha256(c14n(SignedInfo))), 32 bytes, once per assertion."""
    from azure.keyvault.keys.crypto import SignatureAlgorithm

    fake = FakeCryptographyClient()
    kv = KeyVaultKey("https://kv.invalid/keys/k/v1", crypto_client=fake, public_key=fake.private.public_key())
    pem = _cert_for(kv, fake.private)
    xml = sign_assertion(assertion(), SigningKey(kv, pem))
    ((alg, digest),) = fake.calls
    signed_info = etree.fromstring(xml).find("ds:Signature/ds:SignedInfo", NS)
    c14n = etree.tostring(signed_info, method="c14n", exclusive=True, with_comments=False)
    h = hashes.Hash(hashes.SHA256())
    h.update(c14n)
    assert alg == SignatureAlgorithm.rs256 and len(digest) == 32 and digest == h.finalize()
    XMLVerifier().verify(xml, x509_cert=pem)  # and what came back is the signature over exactly that


def _cert_for(kv, private) -> bytes:
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "kv-fake")])
    now = datetime.now(timezone.utc)
    c = x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(kv.public_key()).serial_number(7).not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=9)).sign(private, hashes.SHA256())
    return c.public_bytes(serialization.Encoding.PEM)


def test_a_whole_assertion_signed_through_the_key_vault_key_verifies():
    fake = FakeCryptographyClient()
    kv = KeyVaultKey("https://kv.invalid/keys/k/v1", crypto_client=fake, public_key=fake.private.public_key())
    pem = _cert_for(kv, fake.private)
    key = SigningKey(kv, pem)
    key.check_certificate_matches()
    XMLVerifier().verify(sign_assertion(assertion(), key), x509_cert=pem)
    assert len(fake.calls) == 1
    with pytest.raises(SigningError):  # a certificate for some other key is refused up front
        SigningKey(kv, local_signing_key().cert_pem).check_certificate_matches()


# -- the assertion, per SAP's "Generating a SAML Assertion" ---------------------------------------------


def test_the_assertion_has_every_field_sap_lists():
    a = assertion(user_id="noor")
    s = a.find("s:Subject", NS)
    assert s.findtext("s:NameID", namespaces=NS) == "noor"
    conf = s.find("s:SubjectConfirmation", NS)
    assert conf.get("Method") == "urn:oasis:names:tc:SAML:2.0:cm:bearer"
    data = conf.find("s:SubjectConfirmationData", NS)
    assert data.get("Recipient") == TOKEN_URL
    audiences = a.findall("s:Conditions/s:AudienceRestriction/s:Audience", NS)
    assert [x.text for x in audiences] == ["www.successfactors.com"]
    assert a.findtext("s:Issuer", namespaces=NS) == "goal-coach"
    assert a.findtext("s:AttributeStatement/s:Attribute[@Name='api_key']/s:AttributeValue", namespaces=NS) == "api-key"
    cond = a.find("s:Conditions", NS)
    validity = (parse_dt(cond.get("NotOnOrAfter")) - parse_dt(cond.get("NotBefore"))).total_seconds()
    assert 0 < validity <= 600 == MAX_ASSERTION_VALIDITY_S
    assert (parse_dt(data.get("NotOnOrAfter")) - parse_dt(a.get("IssueInstant"))).total_seconds() <= 600
    assert a.get("Version") == "2.0" and a.get("ID")


@pytest.mark.parametrize("bad", [{"audience": ""}, {"audience": "  "}, {"recipient": "http://api/oauth/token"}, {"recipient": f"{BASE}/oauth/idp"}])
def test_an_assertion_with_an_empty_audience_or_the_wrong_recipient_is_not_built(bad):
    with pytest.raises(ValueError):
        assertion(**bad)


def test_the_provider_needs_an_issuer_and_an_audience():
    http = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(500)))
    for kw in ({"audience": ""}, {"issuer": " "}):
        args = dict(company_id="CO", client_id="k", issuer="i", audience="a", token_url=TOKEN_URL, key=local_signing_key())
        with pytest.raises(ConnectorConfigError):
            SamlBearerProvider(http, mode="mock", **{**args, **kw})


# -- the exchange (HTTP mocked) and the cache -----------------------------------------------------------


class Idp:
    """A mocked /oauth/token: counts exchanges, hands out a distinct token per call."""

    def __init__(self, expires_in: int = 86399, status: int = 200) -> None:
        self.requests: list[httpx.Request] = []
        self.expires_in = expires_in
        self.status = status

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.status != 200:
            return httpx.Response(self.status, json={"error": {"code": "invalid_grant"}})
        return httpx.Response(200, json={"access_token": f"tok-{len(self.requests)}", "token_type": "Bearer", "expires_in": self.expires_in})


class Clock:
    def __init__(self) -> None:
        self.now = 1_000_000.0

    def __call__(self) -> float:
        return self.now


def make(idp: Idp | None = None, clock: Clock | None = None):
    idp = idp or Idp()
    clock = clock or Clock()
    key = local_signing_key()
    http = httpx.Client(transport=httpx.MockTransport(idp))
    provider = SamlBearerProvider(http, company_id="CO", client_id="api-key", issuer="goal-coach", audience="www.successfactors.com", token_url=TOKEN_URL, key=key, mode="mock", cache=TokenCache(clock))
    return provider, idp, clock, key


def session(user="noor", sid="s1", clock: Clock | None = None, ttl: float = 3600.0) -> SfSession:
    return SfSession(user, sid, (clock.now if clock else 1_000_000.0) + ttl)


def test_the_exchange_posts_the_saml2_bearer_grant_with_a_verifiable_assertion():
    provider, idp, clock, key = make()
    assert provider.get_token(session(clock=clock)) == "tok-1"
    (req,) = idp.requests
    assert str(req.url) == TOKEN_URL and req.method == "POST"
    form = {k: v[0] for k, v in parse_qs(req.content.decode()).items()}
    assert form["grant_type"] == GRANT == "urn:ietf:params:oauth:grant-type:saml2-bearer"
    assert (form["company_id"], form["client_id"]) == ("CO", "api-key") and set(form) == {"company_id", "client_id", "grant_type", "assertion"}
    signed = XMLVerifier().verify(base64.b64decode(form["assertion"]), x509_cert=key.cert_pem).signed_xml
    assert signed.findtext("s:Subject/s:NameID", namespaces=NS) == "noor"


def test_a_second_users_session_never_gets_the_first_users_token():
    provider, idp, clock, _ = make()
    first = provider.get_token(session("noor", "s-noor", clock))
    second = provider.get_token(session("ken", "s-ken", clock))
    assert first != second and len(idp.requests) == 2
    # Same session id, different person: still not shared (the key is the pair).
    other = provider.get_token(session("arjun-batra", "s-noor", clock))
    assert other not in (first, second) and len(idp.requests) == 3
    # Same person, a different session: a fresh exchange, not the other session's token.
    again = provider.get_token(session("noor", "s-noor-2", clock))
    assert again not in (first, second, other) and len(idp.requests) == 4
    # Each session keeps its own, with no further exchange.
    assert provider.get_token(session("noor", "s-noor", clock)) == first
    assert provider.get_token(session("ken", "s-ken", clock)) == second
    assert len(idp.requests) == 4
    # And the assertion for each request named its own person.
    names = [XMLVerifier().verify(base64.b64decode(parse_qs(r.content.decode())["assertion"][0]), x509_cert=_.cert_pem).signed_xml.findtext("s:Subject/s:NameID", namespaces=NS) for r in idp.requests]
    assert names == ["noor", "ken", "arjun-batra", "noor"]


def test_the_cache_lifetime_is_capped_by_the_session():
    provider, idp, clock, _ = make()
    s = session(clock=clock, ttl=900)  # the session ends in 15 minutes; the token would last 24 hours
    provider.get_token(s)
    clock.now += 899
    provider.get_token(s)
    assert len(idp.requests) == 1  # still cached just before the session ends
    clock.now += 2  # the session has ended: no token, cached or not, for an expired session
    provider.get_token(SfSession(s.user_id, s.session_id, clock.now + 900))  # a renewed session with the same id: a new exchange
    assert len(idp.requests) == 2


def test_the_cache_lifetime_is_capped_by_the_token():
    provider, idp, clock, _ = make(Idp(expires_in=1000))
    s = session(clock=clock, ttl=86400)
    provider.get_token(s)
    clock.now += 1000 - REFRESH_EARLY_S - 1
    provider.get_token(s)
    assert len(idp.requests) == 1
    clock.now += 2
    provider.get_token(s)
    assert len(idp.requests) == 2


def test_an_expired_session_does_not_hit_the_cache():
    provider, idp, clock, _ = make()
    s = session(clock=clock, ttl=100)
    provider.get_token(s)
    cache = provider.cache
    clock.now += 101
    assert cache.get(s) is None


def test_logout_drops_every_token_of_the_session_and_nothing_else():
    provider, idp, clock, _ = make()
    a, b = session("noor", "s1", clock), session("ken", "s2", clock)
    provider.get_token(a)
    provider.get_token(b)
    provider.end_session("s1")
    provider.get_token(b)
    assert len(idp.requests) == 2  # b is still cached
    provider.get_token(a)
    assert len(idp.requests) == 3  # a was dropped


def test_invalidate_forgets_one_sessions_token():
    provider, idp, clock, _ = make()
    s = session(clock=clock)
    provider.get_token(s)
    provider.invalidate(s)
    provider.get_token(s)
    assert len(idp.requests) == 2


def test_the_cache_is_in_memory_only():
    provider, _, clock, _ = make()
    provider.get_token(session(clock=clock))
    assert type(provider.cache._tokens) is dict  # nothing else: no file, db, or shared store behind it
    src = inspect.getsource(sys.modules[TokenCache.__module__])
    assert not any(w in src for w in ("open(", "sqlite", "redis", "pickle", "shelve", "logging"))


def test_a_refusal_and_a_transport_error_are_connector_errors():
    provider, *_ = make(Idp(status=400))
    with pytest.raises(ConnectorError) as e:
        provider.get_token(session())
    assert e.value.http_status == 400

    def boom(request):
        raise httpx.ConnectError("no route")

    key = local_signing_key()
    down = SamlBearerProvider(httpx.Client(transport=httpx.MockTransport(boom)), company_id="CO", client_id="k", issuer="i", audience="a", token_url=TOKEN_URL, key=key, mode="mock")
    with pytest.raises(ConnectorError):
        down.get_token(session())


def test_a_bad_user_id_never_reaches_the_wire():
    provider, idp, *_ = make()
    with pytest.raises(ConnectorError):
        provider.get_token(SfSession("x' or 1 eq 1", "s", 2e9))
    assert idp.requests == []


def test_a_client_for_one_person_refuses_another_persons_session(tmp_path):
    acc = SuccessFactorsAccess(config.load_sf({}), current_year=2027)
    with pytest.raises(ValueError):
        acc.client("noor", SfSession.stub("ken"))


# -- flows ------------------------------------------------------------------------------------------------


def test_the_flow_has_no_default_live_mode_requires_it_and_mock_mode_ignores_it(monkeypatch, tmp_path):
    assert config.load_sf({}).token_flow == "mock"  # mock: unchanged, nothing to choose
    assert config.load_sf({"SF_TOKEN_FLOW": "saml-keyvault"}).mode == "mock"
    SuccessFactorsAccess(config.load_sf({}), current_year=2027).close()  # mock, no flow set: builds and works
    # Live: SF_TOKEN_FLOW is required and has no default. Startup fails closed, naming it.
    live_sf_env(monkeypatch, tmp_path)
    monkeypatch.delenv("SF_TOKEN_FLOW")
    with pytest.raises(ConnectorConfigError, match=r"SF_TOKEN_FLOW is not set.*no default"):
        config.load_sf(os.environ)
    monkeypatch.setenv("SF_TOKEN_FLOW", "  ")  # blank is not a choice either
    with pytest.raises(ConnectorConfigError, match="SF_TOKEN_FLOW is not set"):
        config.load_sf(os.environ)
    monkeypatch.setenv("SF_TOKEN_FLOW", "saml-keyvault")
    assert config.load_sf(os.environ).token_flow == "saml-keyvault"


def test_the_app_refuses_to_start_live_without_a_flow(monkeypatch, tmp_path):
    from app.settings import Settings
    from app.web import create_app

    live_sf_env(monkeypatch, tmp_path)
    monkeypatch.delenv("SF_TOKEN_FLOW")
    from fastapi.testclient import TestClient

    with pytest.raises(ConnectorConfigError, match="SF_TOKEN_FLOW"):
        with TestClient(create_app(Settings(db_url=f"sqlite:///{tmp_path}/t.db", dist_dir=None, scripted_delay=False))):
            pass


def test_an_unknown_flow_is_refused():
    with pytest.raises(ConnectorConfigError):
        config.load_sf({"SF_TOKEN_FLOW": "basic"})


def test_live_with_the_ias_flow_needs_its_settings_and_builds_the_ias_provider(monkeypatch, tmp_path):
    live_sf_env(monkeypatch, tmp_path)
    monkeypatch.setenv("SF_TOKEN_FLOW", "ias")
    monkeypatch.delenv("SF_KEYVAULT_KEY_ID")  # not needed for ias
    with pytest.raises(ConnectorConfigError, match="SF_IAS_URL.*SF_IAS_PRIVATE_KEY_PATH"):
        config.load_sf(os.environ)
    # Track 1 phase A: see test_sf_ias_provider.py for the flow itself.


def test_live_saml_keyvault_needs_a_key_id(monkeypatch, tmp_path):
    live_sf_env(monkeypatch, tmp_path)
    monkeypatch.delenv("SF_KEYVAULT_KEY_ID")
    with pytest.raises(ConnectorConfigError, match="SF_KEYVAULT_KEY_ID"):
        config.load_sf(os.environ)


def test_live_saml_keyvault_builds_with_a_key_vault_key_and_checks_the_certificate(monkeypatch, tmp_path):
    key = live_sf_env(monkeypatch, tmp_path)
    cfg = config.load_sf(os.environ)
    acc = SuccessFactorsAccess(cfg, current_year=2027)
    assert acc.key.key is key.key and acc.tokens.flow == "saml-keyvault"
    acc.close()
    (tmp_path / "c.pem").write_bytes(local_signing_key().cert_pem)  # a certificate for some other key
    with pytest.raises(SigningError):
        SuccessFactorsAccess(config.load_sf(os.environ), current_year=2027)


# -- CON18 ---------------------------------------------------------------------------------------------------


@pytest.fixture
def web_process(monkeypatch):
    monkeypatch.setattr(con18, "_cron", False)


def test_the_cron_entrypoint_cannot_construct_a_provider(web_process):
    http = httpx.Client(transport=httpx.MockTransport(Idp()))
    args = dict(company_id="CO", client_id="k", issuer="i", audience="a", token_url=TOKEN_URL, key=local_signing_key())
    SamlBearerProvider(http, mode="mock", **args)  # the web process can
    with pytest.raises(con18.Con18Violation, match="loaded"):
        con18.startup_check_cron(env={})  # this test process has SuccessFactors code loaded, as a web process would
    con18.startup_check_cron(env={}, modules=[])
    with pytest.raises(con18.Con18Violation):
        SamlBearerProvider(http, mode="mock", **args)
    with pytest.raises(con18.Con18Violation):
        IasPrincipalPropagationProvider(http, None, lambda session: None)


def test_the_cron_startup_check_refuses_signing_configuration(web_process):
    with pytest.raises(con18.Con18Violation):
        con18.startup_check_cron(env={"SF_KEYVAULT_KEY_ID": "https://kv/keys/k/v"})
    assert con18._cron is False  # a refused check doesn't half-mark the process


def test_the_refresh_main_runs_the_startup_check(web_process, monkeypatch, capsys):
    monkeypatch.setenv("SF_KEYVAULT_KEY_ID", "https://kv/keys/k/v")
    assert refresh.main(["smartsheet"]) == 2
    assert "CON18" in capsys.readouterr().err


def test_the_refresh_entrypoint_imports_no_successfactors_code():
    code = (
        f"import sys; sys.path.insert(0, {str(BACKEND)!r})\n"
        "import app.connectors.refresh as r\n"
        "r.startup_check_cron(env={})\n"
        "bad = sorted(m for m in sys.modules if m.startswith('app.connectors.successfactors') or m.startswith('azure'))\n"
        "print(bad)\n"
        "raise SystemExit(1 if bad else 0)\n"
    )
    out = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stdout + out.stderr


def test_nothing_outside_the_web_builder_constructs_a_provider():
    """A provider class is only ever instantiated in successfactors/web.py (and tests)."""
    import ast

    names = {"SamlBearerProvider", "IasPrincipalPropagationProvider"}
    offenders = []
    for path in (BACKEND / "app").rglob("*.py"):
        if path.name == "web.py" and path.parent.name == "successfactors":
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and getattr(node.func, "id", getattr(node.func, "attr", None)) in names:
                offenders.append(path.name)
    assert offenders == []


def test_the_key_vault_key_is_built_in_one_module_with_exactly_two_importers():
    """CON18's real guard is the cron check (above). This narrower one: `KeyVaultKey` is constructed only in
    successfactors/keyvault.py, and that module is imported only by the web connector and `sf:poc`."""
    import ast

    constructors, importers = [], []
    for path in (BACKEND / "app").rglob("*.py"):
        rel = path.relative_to(BACKEND / "app").as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and getattr(node.func, "id", getattr(node.func, "attr", None)) == "KeyVaultKey":
                constructors.append(rel)
            if isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[-1] == "keyvault":
                importers.append(rel)
            if isinstance(node, ast.ImportFrom) and any(a.name == "keyvault" for a in node.names):
                importers.append(rel)
    assert sorted(set(constructors)) == ["connectors/successfactors/keyvault.py"]
    assert sorted(set(importers)) == ["connectors/successfactors/web.py", "sfpoc/auth.py"]


def test_sf_poc_never_imports_the_web_builder():
    import ast

    for path in (BACKEND / "app" / "sfpoc").glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom):
                imported = [*(node.module or "").split("."), *(a.name for a in node.names)]
                assert not ("successfactors" in imported and "web" in imported), path.name
            if isinstance(node, ast.Import):
                assert not any(a.name.endswith("successfactors.web") for a in node.names), path.name


def test_signing_module_is_the_only_one_importing_azure():
    offenders = [p.name for p in (BACKEND / "app").rglob("*.py") if "azure.keyvault" in p.read_text(encoding="utf-8") and p.name != "signing.py"]
    assert offenders == []
    assert signing.KeyVaultKey


# -- the audit event -----------------------------------------------------------------------------------


def test_a_token_exchange_writes_one_provider_neutral_audit_event(tmp_path):
    import json
    import sqlite3

    from fastapi.testclient import TestClient

    from app.settings import Settings
    from app.telemetry import allowlist
    from app.web import create_app

    with TestClient(create_app(Settings(db_url=f"sqlite:///{tmp_path}/t.db", dist_dir=None, scripted_delay=False))):
        provider, idp, clock, _ = make()
        s = session(clock=clock)
        provider.get_token(s)
        provider.get_token(s)  # a cache hit is not an exchange: no second event
        bad, *_ = make(Idp(status=400))
        with pytest.raises(ConnectorError):
            bad.get_token(session("ken", "s2", clock))
    con = sqlite3.connect(tmp_path / "t.db")
    rows = [(r[3], json.loads(r[4])) for r in con.execute("SELECT * FROM audit_events WHERE event_type = 'sf_token_exchange' ORDER BY id")]
    con.close()
    assert [a["app.token_outcome"] for _, a in rows] == ["issued", "refused"]
    assert [a.get("error.type") for _, a in rows] == [None, "ConnectorError"]
    allow = allowlist.load()
    for sid, a in rows:
        assert sid is None  # no session id, no user id
        assert set(a) == {"app.sf_flow", "app.sf_mode", "app.token_outcome", "app.duration_ms"} | ({"error.type"} & set(a))
        assert a["app.sf_flow"] == "saml-keyvault" and a["app.sf_mode"] == "mock" and isinstance(a["app.duration_ms"], int)  # demo rows say so
        assert allow.span_violation(allow.audit_events["sf_token_exchange"], a) is None
        assert not re.search(r"\b(noor|ken)\b", json.dumps(a))


def test_live_rows_say_live(tmp_path):
    import json

    from fastapi.testclient import TestClient

    from app.settings import Settings
    from app.web import create_app

    with TestClient(create_app(Settings(db_url=f"sqlite:///{tmp_path}/t.db", dist_dir=None, scripted_delay=False))):
        provider, *_ = make()
        provider.mode = "live"
        provider.get_token(session())
    con = sqlite3.connect(tmp_path / "t.db")
    (attrs,) = [json.loads(r[0]) for r in con.execute("SELECT attrs FROM audit_events WHERE event_type = 'sf_token_exchange'")]
    con.close()
    assert attrs["app.sf_mode"] == "live"


# -- the stub session must not survive into SSO ------------------------------------------------------------


def test_the_stub_session_is_mock_only(monkeypatch, tmp_path):
    assert SfSession.stub("noor").session_id == "stub-noor"  # fixed per person: see the TODO on stub()
    SuccessFactorsAccess(config.load_sf({}), current_year=2027).client("noor")  # mock: allowed
    live_sf_env(monkeypatch, tmp_path)
    acc = SuccessFactorsAccess(config.load_sf(os.environ), current_year=2027)
    with pytest.raises(ConnectorConfigError, match="real session"):
        acc.client("noor")  # live with no real session: refused
    acc.client("noor", SfSession("noor", "real-session-id", 4e9))  # a real session is fine
    for name in ("career_runway", "directory"):  # nothing falls back to the stub
        with pytest.raises(ConnectorConfigError):
            getattr(acc, name)("noor")
    acc.close()
