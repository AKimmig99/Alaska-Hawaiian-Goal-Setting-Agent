"""Scratch infra probe: proves the workload-identity split and the passwordless database login, per workload.

Run as a Kubernetes Job under one workload's service account (deploy/scratch/k8s/probe-jobs.yaml). It checks:

  identity   the pod got an Azure workload identity (the webhook injected AZURE_CLIENT_ID and a federated token)
  con18      a cron workload carries no SuccessFactors credential setting (the env half of con18.startup_check_cron)
  sign       Key Vault `sign` on the SuccessFactors signing key: ALLOWED for goals-web, DENIED (403) for the CronJobs.
             This is CON18 / G-10 enforced by Azure RBAC, not by our code.
  database   an Entra access token (no password, no connection string secret) opens Azure SQL, and the database
             role matches the workload (web and refresh may write, nudge may only read).

It prints ONE JSON line of outcomes and exits 0 only if every outcome is the expected one. It never prints a token,
a signature, a key, or an exception message: outcome words, HTTP status codes, SQLSTATEs and exception class names only.

Environment (set by the Job):
  PROBE_WORKLOAD       goals-web | goals-refresh | goals-nudge
  PROBE_EXPECT_SIGN    allowed | denied
  PROBE_EXPECT_WRITE   yes | no          (may this workload write to the database?)
  PROBE_KEY_ID         https://<vault>.vault.azure.net/keys/<name>/<version>  (a key id is not a secret)
  PROBE_SQL_SERVER     <server>.database.windows.net
  PROBE_SQL_DATABASE   database name
"""

from __future__ import annotations

import hashlib
import json
import os
import struct
import sys
import time

CRON_WORKLOADS = ("goals-refresh", "goals-nudge")
# Mirrors backend/app/connectors/con18.py CREDENTIAL_ENV: a cron workload must have none of these.
SF_CREDENTIAL_ENV = ("SF_KEYVAULT_KEY_ID", "SF_IAS_PRIVATE_KEY_PATH")
SQL_SCOPE = "https://database.windows.net/.default"
SQL_COPT_SS_ACCESS_TOKEN = 1256  # msodbcsql: pass an Entra access token instead of a user/password
# Serverless resume (40613 arrives as HY000), network blips, login timeout. 28000 (login refused) is NOT transient.
TRANSIENT_SQLSTATES = ("08001", "08S01", "HYT00", "HY000")


def env(name: str) -> str:
    value = (os.environ.get(name) or "").strip()
    if not value:
        print(json.dumps({"error": f"missing {name}"}))
        sys.exit(2)
    return value


def check_identity() -> dict:
    token_file = os.environ.get("AZURE_FEDERATED_TOKEN_FILE", "")
    ok = bool(os.environ.get("AZURE_CLIENT_ID")) and bool(token_file) and os.path.isfile(token_file)
    return {"outcome": "workload_identity" if ok else "missing"}


def check_con18(workload: str) -> dict:
    if workload not in CRON_WORKLOADS:
        return {"outcome": "not_applicable"}
    present = [n for n in SF_CREDENTIAL_ENV if (os.environ.get(n) or "").strip()]
    return {"outcome": "violation" if present else "clean", "present": present}


def check_sign(credential, key_id: str) -> dict:
    from azure.core.exceptions import ClientAuthenticationError, HttpResponseError
    from azure.keyvault.keys.crypto import CryptographyClient, SignatureAlgorithm

    digest = hashlib.sha256(b"goal-coach scratch probe").digest()
    try:
        result = CryptographyClient(key_id, credential).sign(SignatureAlgorithm.rs256, digest)
    except HttpResponseError as e:
        return {"outcome": "denied" if e.status_code == 403 else "error", "status": e.status_code}
    except ClientAuthenticationError as e:
        return {"outcome": "auth_error", "error": type(e).__name__}
    verified = verify_locally(credential, key_id, digest, bytes(result.signature))
    return {"outcome": "allowed", "signature_verified": verified}


def verify_locally(credential, key_id: str, digest: bytes, signature: bytes) -> str:
    """Check the signature against the key's PUBLIC half (needs keys/read only), so 'allowed' means a real signature."""
    from urllib.parse import urlparse

    from azure.core.exceptions import HttpResponseError
    from azure.keyvault.keys import KeyClient
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import padding, rsa
    from cryptography.hazmat.primitives.asymmetric.utils import Prehashed

    parts = urlparse(key_id)
    _, name, version = [s for s in parts.path.split("/") if s]
    try:
        jwk = KeyClient(f"{parts.scheme}://{parts.netloc}", credential).get_key(name, version).key
    except HttpResponseError as e:
        return f"public_key_unreadable_{e.status_code}"
    public = rsa.RSAPublicNumbers(int.from_bytes(jwk.e, "big"), int.from_bytes(jwk.n, "big")).public_key()
    try:
        public.verify(signature, digest, padding.PKCS1v15(), Prehashed(hashes.SHA256()))
    except InvalidSignature:
        return "invalid"
    return "valid"


def check_database(credential, server: str, database: str) -> dict:
    import pyodbc

    conn_str = (
        "Driver={ODBC Driver 18 for SQL Server};"
        f"Server=tcp:{server},1433;Database={database};"
        "Encrypt=yes;TrustServerCertificate=no;Connection Timeout=30"
    )
    last = ""
    # A serverless database that auto-paused takes up to about a minute to resume: retry with backoff.
    for attempt, wait in enumerate((0, 10, 20, 40)):
        time.sleep(wait)
        token = credential.get_token(SQL_SCOPE).token.encode("utf-16-le")
        attrs = {SQL_COPT_SS_ACCESS_TOKEN: struct.pack(f"<I{len(token)}s", len(token), token)}
        try:
            conn = pyodbc.connect(conn_str, attrs_before=attrs, timeout=30)
            try:
                row = conn.execute(
                    "SELECT 1, IS_ROLEMEMBER('db_datareader'), IS_ROLEMEMBER('db_datawriter'), IS_ROLEMEMBER('db_ddladmin')"
                ).fetchone()
            finally:
                conn.close()
            return {"outcome": "connected", "attempts": attempt + 1, "can_read": row[1] == 1, "can_write": row[2] == 1, "ddl": row[3] == 1}
        except pyodbc.Error as e:
            last = str(e.args[0]) if e.args else type(e).__name__  # the SQLSTATE only, never the message
            if last not in TRANSIENT_SQLSTATES:
                break
    return {"outcome": "failed", "sqlstate": last}


def main() -> int:
    from azure.identity import WorkloadIdentityCredential

    workload = env("PROBE_WORKLOAD")
    expect_sign = env("PROBE_EXPECT_SIGN")
    expect_write = env("PROBE_EXPECT_WRITE") == "yes"
    key_id = env("PROBE_KEY_ID")
    server, database = env("PROBE_SQL_SERVER"), env("PROBE_SQL_DATABASE")

    report: dict = {"workload": workload, "identity": check_identity(), "con18": check_con18(workload)}
    failures = []
    if report["identity"]["outcome"] != "workload_identity":
        failures.append("identity")
    if report["con18"]["outcome"] == "violation":
        failures.append("con18")

    if not failures:
        credential = WorkloadIdentityCredential()  # only the workload identity: never a fallback to the node's identity
        report["sign"] = check_sign(credential, key_id)
        if report["sign"]["outcome"] != expect_sign or report["sign"].get("signature_verified", "valid") != "valid":
            failures.append("sign")
        report["database"] = check_database(credential, server, database)
        db = report["database"]
        if db["outcome"] != "connected" or not db["can_read"] or db["can_write"] != expect_write:
            failures.append("database")

    report["expected"] = {"sign": expect_sign, "write": expect_write}
    report["result"] = "PASS" if not failures else "FAIL"
    report["failed"] = failures
    print(json.dumps(report, sort_keys=True))
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
