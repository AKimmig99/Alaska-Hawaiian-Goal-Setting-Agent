"""Test helper (not a test module): a LocalTestSigner key with a certificate, standing in for Key Vault."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.x509.oid import NameOID

from app.connectors.successfactors import web
from app.connectors.successfactors.signing import LocalTestSigner, SigningKey


def local_signing_key(cn: str = "goal-coach-test") -> SigningKey:
    signer = LocalTestSigner()
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])
    now = datetime.now(timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(signer.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=30))
        .sign(signer.private, hashes.SHA256())
    )
    return SigningKey(signer, cert.public_bytes(serialization.Encoding.PEM))


def live_sf_env(monkeypatch, tmp_path) -> SigningKey:
    """Live SuccessFactors settings (saml-keyvault) with Key Vault replaced by a local test signer."""
    key = local_signing_key()
    (tmp_path / "c.pem").write_bytes(key.cert_pem)
    monkeypatch.setattr(web, "keyvault_signing_key", lambda key_id, cert_pem: SigningKey(key.key, cert_pem))
    for name, value in {
        "SF_MODE": "live", "SF_API_BASE_URL": "https://api-sf.live.invalid", "SF_COMPANY_ID": "CO", "SF_CLIENT_ID": "k",
        "SF_TOKEN_FLOW": "saml-keyvault", "SF_KEYVAULT_KEY_ID": "https://kv.invalid/keys/sf/v1",
        "SF_SAML_CERT_PATH": str(tmp_path / "c.pem"), "SF_SAML_ISSUER": "goal-coach",
        "SF_SAML_AUDIENCE": "www.successfactors.com", "SF_PLAN_YEARS": "7:2027,6:2026", "SF_INITIATIVES_PROPERTY": "none",
    }.items():
        monkeypatch.setenv(name, value)
    return key
