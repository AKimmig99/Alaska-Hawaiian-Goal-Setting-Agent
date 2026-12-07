"""Real Key Vault proof for the Track 3 fallback (SamlBearerProvider, Key Vault-signed). Throwaway.

Run from the repo root with `az login` done:  backend python:  python docs/sf-auth/keyvault_proof.py
It selects subscription qa-eus-subxn-iglab-001, makes a new resource group and a Standard RBAC-mode
Key Vault, gives the signed-in identity Key Vault Crypto Officer and Crypto User on that vault only,
creates a non-exportable RSA 2048 key, signs a SAML assertion through successfactors/signing.py,
verifies it with xmlsec1 against the public certificate, shows the key can't be exported, and then
ALWAYS cleans up: removes the two role assignments, deletes the resource group, purges the vault and
confirms with `az group exists` and `az keyvault list-deleted`. It only deletes what it created.

If Azure refuses a step (policy or permissions) it stops, cleans up whatever it made, and says so.
Nothing secret is logged: no tokens, no private key (there is none here), only public values.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import secrets
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))
LOG = Path(__file__).with_name("keyvault-proof-log.txt")
SUBSCRIPTION = "qa-eus-subxn-iglab-001"
LOCATION = "eastus"
RG = f"rg-alaska-sf-kvproof-{datetime.date.today():%Y%m%d}"
VAULT = f"kvproof{secrets.token_hex(5)}"  # 3-24 chars, globally unique
KEY = "sf-saml-signing"

created: dict = {"rg": False, "vault": False, "vault_id": None, "roles": []}
_log = LOG.open("w", encoding="utf-8")


class Refused(Exception):
    pass


def say(text: str = "") -> None:
    line = f"[{datetime.datetime.now(datetime.timezone.utc):%H:%M:%SZ}] {text}" if text else ""
    print(line, flush=True)
    _log.write(line + "\n")
    _log.flush()


def az(*args: str, ok: bool = False, show: bool = True) -> tuple[int, str]:
    """Runs az, logs the command and its output. Raises Refused on failure unless ok=True."""
    cmd = ["az", *args, "-o", "json", "--only-show-errors"] if "-o" not in args and "--output" not in args else ["az", *args, "--only-show-errors"]
    say("$ az " + " ".join(args))
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=900)
    out = (p.stdout or "").strip()
    err = "\n".join(line for line in (p.stderr or "").splitlines() if "SyntaxWarning" not in line and "\\/" not in line and "following actions" not in line).strip()
    if show and out:
        say(out if len(out) < 4000 else out[:4000] + " ...[truncated]")
    if err:
        say("stderr: " + err[:6000])
    say(f"exit {p.returncode}")
    if p.returncode != 0 and not ok:
        raise Refused(f"az {' '.join(args[:3])} failed: {err[:600] or out[:300]}")
    return p.returncode, out


def jq(out: str):
    return json.loads(out) if out else None


def prove() -> None:
    from azure.identity import DefaultAzureCredential
    from azure.keyvault.keys import KeyClient
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization

    from app.connectors.successfactors.signing import KeyVaultKey, SigningError, SigningKey, self_signed_certificate, sign_assertion
    from app.connectors.successfactors.token import build_assertion

    say("== 1. Preflight")
    az("account", "set", "--subscription", SUBSCRIPTION)
    _, out = az("account", "show", "--query", "{name:name, user:user.name}")
    if jq(out)["name"] != SUBSCRIPTION:
        raise Refused("the selected subscription is not " + SUBSCRIPTION)
    _, out = az("group", "exists", "--name", RG, "-o", "tsv")
    if out.strip() != "false":
        raise Refused(f"resource group {RG} already exists: not touching it")
    _, out = az("ad", "signed-in-user", "show", "--query", "{id:id, upn:userPrincipalName}")
    me = jq(out)

    say("== 2. Create the resource group and a Standard, RBAC-mode Key Vault")
    az("group", "create", "--name", RG, "--location", LOCATION, "--tags", "purpose=throwaway-keyvault-proof", "--query", "{name:name, location:location}")
    created["rg"] = True
    created["vault"] = True  # set before the call: a half-made vault is still ours to remove
    _, out = az("keyvault", "create", "--name", VAULT, "--resource-group", RG, "--location", LOCATION, "--sku", "standard",
                "--enable-rbac-authorization", "true", "--enable-purge-protection", "false", "--retention-days", "7",
                "--query", "{name:name, sku:properties.sku.name, rbac:properties.enableRbacAuthorization, purgeProtection:properties.enablePurgeProtection, id:id}")
    created["vault_id"] = jq(out)["id"]

    say("== 3. Grant the signed-in identity Crypto Officer (create the key) and Crypto User (sign), on this vault only")
    for role in ("Key Vault Crypto Officer", "Key Vault Crypto User"):
        _, out = az("role", "assignment", "create", "--assignee-object-id", me["id"], "--assignee-principal-type", "User", "--role", role,
                    "--scope", created["vault_id"], "--query", "{id:id, role:roleDefinitionName}")
        created["roles"].append(jq(out)["id"])

    say("== 4. Create an RSA 2048 key (software-protected key in a Standard vault: private half can't be read out)")
    for attempt in range(1, 13):  # role assignments take a while to reach the data plane
        rc, out = az("keyvault", "key", "create", "--vault-name", VAULT, "--name", KEY, "--kty", "RSA", "--size", "2048", "--ops", "sign", "verify",
                     "--query", "{kid:key.kid, kty:key.kty, ops:key.keyOps, exportable:attributes.exportable}", ok=True, show=False)
        if rc == 0:
            break
        say(f"role assignment not effective yet (attempt {attempt}); waiting 20 s")
        time.sleep(20)
    else:
        raise Refused("could not create the key within 4 minutes (role propagation or policy)")
    info = jq(out)
    kid = info["kid"]
    say(f"key created: kid={kid} kty={info['kty']} ops={info['ops']} attributes.exportable={info['exportable']}")

    say("== 5. Sign a SAML assertion through the adapter (the digest goes to Key Vault; the key stays)")
    cred = DefaultAzureCredential()
    kv = KeyVaultKey(kid, credential=cred)
    say(f"public key from Key Vault: RSA {kv.key_size} bits")
    cert_pem = self_signed_certificate(kv, "goal-coach-sf-kvproof", days=30)  # sign call 1: the certificate's TBS
    say("self-signed public certificate (public, safe to log):")
    say(cert_pem.decode().strip())
    key = SigningKey(kv, cert_pem)
    key.check_certificate_matches()
    assertion = build_assertion(user_id="kvproof-user", client_id="kvproof-api-key", issuer="goal-coach", audience="www.successfactors.com", recipient="https://api-sf.example.invalid/oauth/token")
    signed = sign_assertion(assertion, key)  # sign call 2: SignedInfo digest
    work = Path(tempfile.mkdtemp(prefix="kvproof-"))
    (work / "assertion.xml").write_bytes(signed)
    (work / "cert.pem").write_bytes(cert_pem)
    say(f"signed assertion: {len(signed)} bytes, sha256={hashlib.sha256(signed).hexdigest()} (content not logged)")
    from lxml import etree

    ns = {"ds": "http://www.w3.org/2000/09/xmldsig#"}
    root = etree.fromstring(signed)
    say("SignatureMethod:    " + root.find(".//ds:SignatureMethod", ns).get("Algorithm"))
    say("CanonicalizationMethod: " + root.find(".//ds:CanonicalizationMethod", ns).get("Algorithm"))
    say("DigestMethod:       " + root.find(".//ds:DigestMethod", ns).get("Algorithm"))
    say("KeyInfo carries X509Certificate: " + str(root.find(".//ds:KeyInfo/ds:X509Data/ds:X509Certificate", ns) is not None))

    say("== 6. Verify with xmlsec1 against the public certificate (an independent verifier)")
    base = ["xmlsec1", "--verify", "--trusted-pem", str(work / "cert.pem"), "--id-attr:ID", "urn:oasis:names:tc:SAML:2.0:assertion:Assertion"]
    say("$ xmlsec1 --version")
    say(subprocess.run(["xmlsec1", "--version"], capture_output=True, text=True).stdout.strip())
    say("$ xmlsec1 --verify --trusted-pem cert.pem --id-attr:ID urn:oasis:names:tc:SAML:2.0:assertion:Assertion assertion.xml")
    p = subprocess.run([*base, str(work / "assertion.xml")], capture_output=True, text=True)
    say((p.stdout + p.stderr).strip())
    say(f"exit {p.returncode}")
    if p.returncode != 0:
        raise Refused("xmlsec1 did not verify the signature")
    (work / "tampered.xml").write_bytes(signed.replace(b">kvproof-user<", b">someone-else<"))
    say("$ xmlsec1 --verify ... tampered.xml   (NameID changed after signing: must FAIL)")
    p = subprocess.run([*base, str(work / "tampered.xml")], capture_output=True, text=True)
    say((p.stdout + p.stderr).strip().splitlines()[0] if (p.stdout + p.stderr).strip() else "")
    say(f"exit {p.returncode}")
    if p.returncode == 0:
        raise Refused("xmlsec1 accepted a tampered assertion")

    say("== 7. The private key can't be exported")
    for call, fn in (("adapter.private_numbers()", lambda: kv.private_numbers()), ("adapter.private_bytes()", lambda: kv.private_bytes(None, None, None))):
        try:
            fn()
        except SigningError as e:
            say(f"{call}: refused ({e})")
        else:
            raise Refused(f"{call} did not refuse")
    jwk = KeyClient(f"https://{VAULT}.vault.azure.net", cred).get_key(KEY).key
    say(f"Key Vault's own key material (get key): public n/e present = {jwk.n is not None and jwk.e is not None}; private d/p/q/dp/dq/qi present = {any(v is not None for v in (jwk.d, jwk.p, jwk.q, jwk.dp, jwk.dq, jwk.qi))}")
    say("download via the CLI returns only the public key:")
    pub = work / "pub.pem"
    az("keyvault", "key", "download", "--vault-name", VAULT, "--name", KEY, "--file", str(pub), "--encoding", "PEM", "-o", "none")
    say("first line of the downloaded file: " + pub.read_text().splitlines()[0])
    say("asking Key Vault to release (export) the key, which a non-exportable key must refuse:")
    rc, _ = az("rest", "--method", "post", "--url", f"https://{VAULT}.vault.azure.net/keys/{KEY}/release?api-version=7.5",
               "--resource", "https://vault.azure.net", "--body", '{"target_attestation_token": "x"}', "-o", "none", ok=True)
    if rc == 0:
        raise Refused("Key Vault released the key: it is exportable")
    say("refused, as expected")
    _ = (x509, serialization)


def cleanup() -> bool:
    say("== 8. Cleanup (only what this run created)")
    ok = True
    for attempt in range(1, 6):
        ok = True
        for rid in list(created["roles"]):
            rc, _ = az("role", "assignment", "delete", "--ids", rid, "-o", "none", ok=True)
            if rc == 0:
                created["roles"].remove(rid)
            else:
                ok = False
        if created["rg"]:
            rc, _ = az("group", "delete", "--name", RG, "--yes", "-o", "none", ok=True)
            _, ex = az("group", "exists", "--name", RG, "-o", "tsv", ok=True)
            if ex.strip() == "false":
                created["rg"] = False
            else:
                ok = False
        if created["vault"]:
            _, deleted = az("keyvault", "list-deleted", "--query", f"[?name=='{VAULT}'].name", "-o", "tsv", ok=True)
            if VAULT in deleted:
                rc, _ = az("keyvault", "purge", "--name", VAULT, "--location", LOCATION, "-o", "none", ok=True)
            _, deleted = az("keyvault", "list-deleted", "--query", f"[?name=='{VAULT}'].name", "-o", "tsv", ok=True)
            if VAULT not in deleted and not created["rg"]:
                created["vault"] = False
            else:
                ok = False
        if ok:
            break
        say(f"cleanup incomplete (attempt {attempt}); retrying in 30 s")
        time.sleep(30)
    say("== 9. Confirm")
    _, ex = az("group", "exists", "--name", RG, "-o", "tsv", ok=True)
    _, deleted = az("keyvault", "list-deleted", "--query", f"[?name=='{VAULT}']", ok=True)
    say(f"az group exists {RG} -> {ex.strip()}")
    say(f"az keyvault list-deleted (name == {VAULT}) -> {deleted.strip()}")
    gone = ex.strip() == "false" and deleted.strip() in ("[]", "")
    left = [k for k in ("rg", "vault") if created[k]] + [f"role assignment {r}" for r in created["roles"]]
    say("WHAT STILL EXISTS: " + ("nothing from this run" if gone and not left else f"{left or 'check above'} (RG {RG}, vault {VAULT})"))
    return gone and not left


def main() -> int:
    say(f"Key Vault proof, {datetime.datetime.now(datetime.timezone.utc):%Y-%m-%d} (resource group {RG}, vault {VAULT})")
    status = 0
    try:
        prove()
        say("RESULT: proof complete")
    except Refused as e:
        say(f"STOPPED: {e}")
        status = 1
    except Exception as e:  # keep going to cleanup
        say(f"STOPPED: {type(e).__name__}: {str(e)[:300]}")
        status = 1
    finally:
        clean = cleanup()
    return status or (0 if clean else 2)


if __name__ == "__main__":
    raise SystemExit(main())
