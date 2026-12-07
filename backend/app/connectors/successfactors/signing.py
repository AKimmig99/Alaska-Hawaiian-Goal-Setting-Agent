"""Signing the SuccessFactors SAML assertion, through a library, with a key that can't be exported.

signxml 5.x has an official extension point for remote keys: `ExternalSigningKey(public_key, signer)`.
XMLSigner builds and canonicalizes SignedInfo, then calls our `signer(SigningRequest(data, alg))`.
Ours hashes `data` locally (SHA-256) and sends only the 32-byte digest to Key Vault
(`CryptographyClient.sign(RS256, digest)`); signxml verifies the returned signature against the
public key. The private key never leaves the vault, and this process never holds it. signxml builds
the XML-DSig, so exclusive c14n, the Reference and the transforms are the library's, not ours
(hand-built signers pass xmlsec1 and still fail at the service provider).

What this does NOT do: bound who the key signs for. Whoever can call Key Vault `sign` with this
identity can sign an assertion for any user (R98). Only SuccessFactors' Bind to Users limits that.

SHA-1 is impossible here: `sign_assertion` has no algorithm parameter (rsa-sha256 and a SHA-256
digest, fixed) and the signer callback refuses every method but rsa-sha256.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

from ...secret_files import app_env, check_azure_env

from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding as asym_padding
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.asymmetric.utils import Prehashed
from lxml import etree
from signxml import ExternalSigningKey, SignatureMethod, SigningRequest, XMLSigner, methods

C14N_EXC = "http://www.w3.org/2001/10/xml-exc-c14n#"


class SigningError(Exception):
    """Signing refused or failed. The message never carries key material or assertion content."""


class RemoteRsaSha256Key:
    """An RSA key whose private half is elsewhere. Not a cryptography RSAPrivateKey (subclassing that ABC
    breaks when cryptography adds an abstract method): signxml gets it through its own extension point,
    `ExternalSigningKey`, which hands the callback a `SigningRequest`. Only rsa-sha256 is ever signed."""

    def __init__(self, public_key: rsa.RSAPublicKey, sign_digest: Callable[[bytes], bytes]) -> None:
        self._public = public_key
        self._sign_digest = sign_digest

    @property
    def key_size(self) -> int:
        return self._public.key_size

    def public_key(self) -> rsa.RSAPublicKey:
        return self._public

    def sign_sha256(self, data: bytes) -> bytes:
        """RSASSA-PKCS1-v1_5 over SHA-256(data): hashed here, only the 32-byte digest goes out."""
        h = hashes.Hash(hashes.SHA256())
        h.update(data)
        return self._sign_digest(h.finalize())

    def _on_request(self, request: SigningRequest) -> bytes:
        if request.signature_algorithm != SignatureMethod.RSA_SHA256:
            raise SigningError("only rsa-sha256 may be signed")
        return self.sign_sha256(request.data)

    def external_key(self) -> ExternalSigningKey:
        """What XMLSigner.sign(key=...) takes. signxml checks each signature against the public key."""
        return ExternalSigningKey(public_key=self._public, signer=self._on_request)


class LocalTestSigner(RemoteRsaSha256Key):
    """A locally generated key, for unit tests only. Refuses to load unless pytest is running, so
    it can't become a production signer by accident."""

    def __init__(self) -> None:
        if "pytest" not in sys.modules:
            raise SigningError("LocalTestSigner is for unit tests only")
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        super().__init__(key.public_key(), lambda digest: key.sign(digest, asym_padding.PKCS1v15(), Prehashed(hashes.SHA256())))
        self.private = key  # tests build their certificate from it


def azure_credential(env: Mapping[str, str] | None = None) -> Any:
    """Local: DefaultAzureCredential (`az login` on a laptop). Anywhere else: the workload identity only
    (WorkloadIdentityCredential reads AZURE_CLIENT_ID, AZURE_TENANT_ID and AZURE_FEDERATED_TOKEN_FILE), and a
    client secret or certificate password in the environment is refused, never used."""
    env = os.environ if env is None else env
    if app_env(env) == "local":
        from azure.identity import DefaultAzureCredential

        return DefaultAzureCredential()
    check_azure_env(env)
    from azure.identity import WorkloadIdentityCredential

    return WorkloadIdentityCredential(
        tenant_id=env.get("AZURE_TENANT_ID"), client_id=env.get("AZURE_CLIENT_ID"), token_file_path=env.get("AZURE_FEDERATED_TOKEN_FILE")
    )


class KeyVaultKey(RemoteRsaSha256Key):
    """A Key Vault RSA key (RS256). `key_id` is the key's full identifier, with its version:
    https://<vault>.vault.azure.net/keys/<name>/<version>. Credentials come from
    DefaultAzureCredential: the web workload identity in AKS, `az login` on a laptop."""

    def __init__(self, key_id: str, *, credential: Any = None, crypto_client: Any = None, public_key: rsa.RSAPublicKey | None = None) -> None:
        from azure.keyvault.keys.crypto import SignatureAlgorithm

        if crypto_client is None or public_key is None:
            from azure.identity import DefaultAzureCredential
            from azure.keyvault.keys import KeyClient
            from azure.keyvault.keys.crypto import CryptographyClient

            credential = credential or azure_credential()
            parts = urlparse(key_id)
            segments = [s for s in parts.path.split("/") if s]
            if len(segments) != 3 or segments[0] != "keys":
                raise SigningError("SF_KEYVAULT_KEY_ID must be https://<vault>/keys/<name>/<version>")
            jwk = KeyClient(f"{parts.scheme}://{parts.netloc}", credential).get_key(segments[1], segments[2]).key
            if jwk.kty not in ("RSA", "RSA-HSM") or jwk.n is None or jwk.e is None:
                raise SigningError("the Key Vault key is not an RSA key")
            public_key = rsa.RSAPublicNumbers(int.from_bytes(jwk.e, "big"), int.from_bytes(jwk.n, "big")).public_key()
            crypto_client = CryptographyClient(key_id, credential)
        self._alg = SignatureAlgorithm.rs256
        self._client = crypto_client
        super().__init__(public_key, self._remote_sign)

    def _remote_sign(self, digest: bytes) -> bytes:
        return bytes(self._client.sign(self._alg, digest).signature)


@dataclass(frozen=True)
class SigningKey:
    """What signs the assertion and the public certificate that goes in KeyInfo. `key` is PEM bytes
    (the throwaway mock-mode key) or a RemoteRsaSha256Key (Key Vault, or LocalTestSigner in tests)."""

    key: bytes | RemoteRsaSha256Key = field(repr=False)
    cert_pem: bytes = field(repr=False)

    def check_certificate_matches(self) -> None:
        if isinstance(self.key, RemoteRsaSha256Key):
            cert_pub = x509.load_pem_x509_certificate(self.cert_pem).public_key()
            if not isinstance(cert_pub, rsa.RSAPublicKey) or cert_pub.public_numbers() != self.key.public_key().public_numbers():
                raise SigningError("the certificate is not the public half of the signing key")


def sign_assertion(assertion: etree._Element, key: SigningKey) -> bytes:
    """Enveloped XML-DSig, exclusive c14n, SHA-256 digest, rsa-sha256. None of it is a parameter."""
    signer = XMLSigner(method=methods.enveloped, signature_algorithm="rsa-sha256", digest_algorithm="sha256", c14n_algorithm=C14N_EXC)
    signing_key = key.key.external_key() if isinstance(key.key, RemoteRsaSha256Key) else key.key
    signed = signer.sign(assertion, key=signing_key, cert=key.cert_pem, reference_uri=assertion.get("ID"))
    return etree.tostring(signed)


def self_signed_certificate(key: RemoteRsaSha256Key, common_name: str, *, days: int = 365) -> bytes:
    """A self-signed X.509 certificate (PEM) for the key's public half, signed by the key itself.

    For the key that Alaska registers on the OAuth client. The private key is not needed here: the
    to-be-signed bytes are built with a throwaway key, then signed once through `key.sign` (a Key
    Vault `sign` call) and the signature is put in the certificate. Needs only the Crypto User role.
    """
    import datetime

    from cryptography.hazmat.primitives import serialization
    from cryptography.x509.oid import NameOID

    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name)])
    now = datetime.datetime.now(datetime.timezone.utc)
    placeholder = rsa.generate_private_key(public_exponent=65537, key_size=2048)  # only to build the TBS bytes
    draft = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=days))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .sign(placeholder, hashes.SHA256())
    )
    signature = key.sign_sha256(draft.tbs_certificate_bytes)
    sha256_with_rsa = bytes.fromhex("300d06092a864886f70d01010b0500")  # AlgorithmIdentifier

    def der(tag: int, body: bytes) -> bytes:
        n = len(body)
        length = bytes([n]) if n < 128 else (b"\x82" + n.to_bytes(2, "big") if n < 65536 else b"\x83" + n.to_bytes(3, "big"))
        return bytes([tag]) + length + body

    certificate = x509.load_der_x509_certificate(der(0x30, draft.tbs_certificate_bytes + sha256_with_rsa + der(0x03, b"\x00" + signature)))
    key.public_key().verify(certificate.signature, certificate.tbs_certificate_bytes, asym_padding.PKCS1v15(), hashes.SHA256())
    return certificate.public_bytes(serialization.Encoding.PEM)
