"""Check the job-description library configuration WITHOUT calling anything: no network, no token.

    python -m app.jobs.jd_check_config                                    (npm run jd:check-config)

One line per check, PASS or FAIL, with variable NAMES only (never values, never anything about the key). Live: every
required JD_* variable is present and well-formed (https host, site path, folder), the certificate and key files exist,
are readable and the key belongs to the certificate, the headings and aliases files load and validate, the database URL
parses, and no SuccessFactors credential variable is set (CON18). Without JD_MODE=live it validates the mock
configuration and says so. Exit 0 only if every check passes.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import TextIO

from sqlalchemy.engine import make_url

from ..connectors.con18 import CREDENTIAL_ENV
from ..connectors.errors import ConnectorConfigError
from ..rolecontext.clean import load_cleaner_config
from ..rolecontext.matching import load_aliases
from ..settings import Settings
from . import jd_config as jd
from .jd_config import LIVE, MOCK


def _keypair_matches(cert_path: Path, key_path: Path) -> tuple[bool, str]:
    """(ok, problem). The problem is a category; nothing about the material leaves this function."""
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization

    try:
        cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
    except (OSError, ValueError):
        return False, "JD_CLIENT_CERT_PATH is not a readable PEM certificate"
    try:
        key = serialization.load_pem_private_key(key_path.read_bytes(), password=None)
    except (OSError, ValueError, TypeError):
        return False, "JD_CLIENT_KEY_PATH is not a readable, unencrypted PEM private key"
    spki = serialization.PublicFormat.SubjectPublicKeyInfo
    der = serialization.Encoding.DER
    if cert.public_key().public_bytes(der, spki) != key.public_key().public_bytes(der, spki):
        return False, "JD_CLIENT_KEY_PATH does not match JD_CLIENT_CERT_PATH"
    return True, ""


def checks(env: Mapping[str, str]) -> list[tuple[bool, str]]:
    results: list[tuple[bool, str]] = []

    def check(ok: bool, text: str) -> None:
        results.append((ok, text))

    try:
        mode = jd.mode_of(env)
    except ConnectorConfigError:
        return [(False, "JD_MODE is 'mock' or 'live'")]
    r = jd.raw(env)
    check(True, f"JD_MODE = {mode}" + ("  (the MOCK configuration: no credentials are needed or read)" if mode == MOCK else ""))

    if mode == LIVE:
        bad = dict(jd.problems(env))
        for name in (*jd.LIVE_REQUIRED, *jd.SITE_NAMES, "JD_FOLDER", "JD_TIMEOUT_S"):
            if name in bad:
                check(False, f"{name} is {'missing' if bad[name] == 'missing' else 'malformed'}")
            elif name in r:
                check(True, f"{name} is set and well-formed")
        cert, key = r.get("JD_CLIENT_CERT_PATH"), r.get("JD_CLIENT_KEY_PATH")
        if cert and key:
            ok, problem = _keypair_matches(Path(cert), Path(key))
            check(ok, "JD_CLIENT_CERT_PATH and JD_CLIENT_KEY_PATH are readable and form a pair" if ok else problem)

    headings, aliases = jd.option_files(env)
    for name, path, loader in (("JD_HEADINGS_FILE", headings, load_cleaner_config), ("JD_ALIASES_FILE", aliases, load_aliases)):
        try:
            loader(path)
            check(True, f"{name} " + ("loads and validates" if path else "is not set: the built-in file loads and validates"))
        except Exception as e:  # noqa: BLE001 - never echo what the file said
            check(False, f"{name} does not load or validate ({type(e).__name__})")

    url = (env.get("GOAL_COACH_DB_URL") or "").strip() or Settings().db_url
    try:
        make_url(url)
        check(True, "GOAL_COACH_DB_URL parses")
    except Exception:  # noqa: BLE001
        check(False, "GOAL_COACH_DB_URL does not parse as a database URL")

    present = [n for n in CREDENTIAL_ENV if (env.get(n) or "").strip()]
    check(not present, "CON18: no SuccessFactors credential variable is set" if not present else f"CON18: {', '.join(present)} must not be set for this job")
    return results


def run(argv: list[str] | None = None, env: Mapping[str, str] | None = None, out: TextIO | None = None) -> int:
    out = out or sys.stdout
    env = os.environ if env is None else env
    results = checks(env)
    for ok, text in results:
        print(f"{'PASS' if ok else 'FAIL'}  {text}", file=out)
    good = all(ok for ok, _ in results)
    print("All checks passed." if good else "Some checks failed.", file=out)
    return 0 if good else 1


if __name__ == "__main__":
    raise SystemExit(run(sys.argv[1:]))
