"""Configuration of the job-description library job, from the environment. Mock unless told otherwise, fail closed.

This is the ONLY module that reads `JD_*` variables (tests/test_role_context_credentials.py checks it), and the Graph
credential is a certificate: key and certificate come from FILE PATHS, never from a value in the environment, and there
is no client-secret option. Live uses the real Graph and Entra endpoints (constants in connectors/config.py); mock uses
the `.invalid` hosts and the in-process fake.

    JD_MODE            mock (default) | live. Anything else is an error.
    -- live only; every one required unless marked optional --
    JD_TENANT_ID       Entra tenant of the app registration
    JD_CLIENT_ID       the app registration's client id
    JD_CLIENT_CERT_PATH  path to the PEM certificate registered on the app
    JD_CLIENT_KEY_PATH   path to its unencrypted PEM private key
    JD_SITE_HOST       SharePoint host, e.g. contoso.sharepoint.com   (with JD_SITE_PATH, or give JD_SITE_ID)
    JD_SITE_PATH       server-relative site path, e.g. /sites/careers
    JD_SITE_ID         the Graph site id, instead of host + path
    JD_LIBRARY_NAME    the document library's name (matched to the drive's name)
    JD_FOLDER          optional: a folder inside the library (not recursive)
    -- any mode --
    JD_HEADINGS_FILE   optional: override of the cleaner's headings.yaml
    JD_ALIASES_FILE    optional: override of the matcher's aliases.yaml
    JD_TIMEOUT_S       optional: HTTP timeout, seconds (default 30)
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from ..connectors.config import GRAPH_LIVE_BASE, GRAPH_LIVE_LOGIN, GRAPH_MOCK_BASE, GRAPH_MOCK_LOGIN, LIVE, MOCK
from ..connectors.errors import ConnectorConfigError
from ..connectors.graph.fake_library import MOCK_FOLDER, MOCK_LIBRARY, MOCK_SITE_HOST, MOCK_SITE_PATH

MOCK_TENANT = "00000000-0000-4000-8000-00000000mock"
MOCK_CLIENT_ID = "mock-client-id"
MOCK_CLIENT_SECRET = "mock-client-secret"  # the fake's token endpoint only; live has no secret path
DEFAULT_TIMEOUT_S = 30.0

# name -> required in live mode
LIVE_REQUIRED = ("JD_TENANT_ID", "JD_CLIENT_ID", "JD_CLIENT_CERT_PATH", "JD_CLIENT_KEY_PATH", "JD_LIBRARY_NAME")
SITE_NAMES = ("JD_SITE_ID", "JD_SITE_HOST", "JD_SITE_PATH")
OPTIONAL = ("JD_FOLDER", "JD_HEADINGS_FILE", "JD_ALIASES_FILE", "JD_TIMEOUT_S")
NAMES = ("JD_MODE", *LIVE_REQUIRED, *SITE_NAMES, *OPTIONAL)

_HOST = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?$")


@dataclass(frozen=True)
class JdConfig:
    mode: str
    api_base_url: str
    login_base_url: str
    tenant_id: str
    client_id: str = field(repr=False)
    client_secret: str | None = field(repr=False)  # the mock only
    cert_path: Path | None = field(repr=False)
    key_path: Path | None = field(repr=False)
    site_host: str | None
    site_path: str | None
    site_id: str | None
    library_name: str
    folder: str | None
    headings_file: Path | None
    aliases_file: Path | None
    timeout_s: float

    @property
    def live(self) -> bool:
        return self.mode == LIVE


def raw(env: Mapping[str, str] | None = None) -> dict[str, str]:
    """Every JD_* variable that is set and non-blank, stripped. The one place the environment is read."""
    env = os.environ if env is None else env
    return {n: (env.get(n) or "").strip() for n in NAMES if (env.get(n) or "").strip()}


def mode_of(env: Mapping[str, str] | None = None) -> str:
    value = raw(env).get("JD_MODE", MOCK).lower()
    if value not in (MOCK, LIVE):
        raise ConnectorConfigError("JD_MODE must be 'mock' or 'live'.")
    return value


def option_files(env: Mapping[str, str] | None = None) -> tuple[Path | None, Path | None]:
    """(headings override, aliases override): no credential, so the export may read them in any mode."""
    r = raw(env)
    return (Path(r["JD_HEADINGS_FILE"]) if "JD_HEADINGS_FILE" in r else None, Path(r["JD_ALIASES_FILE"]) if "JD_ALIASES_FILE" in r else None)


def _timeout(r: Mapping[str, str]) -> float | None:
    if "JD_TIMEOUT_S" not in r:
        return DEFAULT_TIMEOUT_S
    try:
        value = float(r["JD_TIMEOUT_S"])
    except ValueError:
        return None
    return value if value > 0 else None


def _folder_ok(folder: str) -> bool:
    parts = folder.strip("/").split("/")
    return all(p and p not in (".", "..") for p in parts)


def problems(env: Mapping[str, str] | None = None) -> list[tuple[str, str]]:
    """(variable name, 'missing' | 'format') for everything wrong with the LIVE configuration. Names only,
    never values. Independent of JD_MODE: the check command and `load` both use it."""
    r = raw(env)
    out: list[tuple[str, str]] = [(n, "missing") for n in LIVE_REQUIRED if n not in r]
    if "JD_SITE_ID" not in r:
        out += [(n, "missing") for n in ("JD_SITE_HOST", "JD_SITE_PATH") if n not in r]
    if "JD_SITE_HOST" in r and not _HOST.match(r["JD_SITE_HOST"]):
        out.append(("JD_SITE_HOST", "format"))  # a host only: no scheme, no path
    if "JD_SITE_PATH" in r and not (r["JD_SITE_PATH"].startswith("/") and "//" not in r["JD_SITE_PATH"] and ".." not in r["JD_SITE_PATH"].split("/")):
        out.append(("JD_SITE_PATH", "format"))
    if "JD_FOLDER" in r and not _folder_ok(r["JD_FOLDER"]):
        out.append(("JD_FOLDER", "format"))
    if _timeout(r) is None:
        out.append(("JD_TIMEOUT_S", "format"))
    return out


def load(env: Mapping[str, str] | None = None, *, force_mock: bool = False) -> JdConfig:
    """The job's configuration. `force_mock` (the --fake flag) ignores the environment's mode, site and credentials."""
    r = raw(env)
    headings, aliases = option_files(env)
    mode = MOCK if force_mock else mode_of(env)
    if mode == MOCK:
        return JdConfig(
            mode=MOCK, api_base_url=GRAPH_MOCK_BASE, login_base_url=GRAPH_MOCK_LOGIN, tenant_id=MOCK_TENANT,
            client_id=MOCK_CLIENT_ID, client_secret=MOCK_CLIENT_SECRET, cert_path=None, key_path=None,
            site_host=MOCK_SITE_HOST, site_path=MOCK_SITE_PATH, site_id=None, library_name=MOCK_LIBRARY, folder=MOCK_FOLDER,
            headings_file=headings, aliases_file=aliases, timeout_s=_timeout(r) or DEFAULT_TIMEOUT_S,
        )
    found = problems(env)
    missing = [n for n, kind in found if kind == "missing"]
    if missing:
        raise ConnectorConfigError(f"The job-description library is set to live but these variables are missing: {', '.join(missing)}.")
    bad = [n for n, kind in found if kind == "format"]
    if bad:
        raise ConnectorConfigError(f"The job-description library is set to live but these variables are malformed: {', '.join(bad)}.")
    return JdConfig(
        mode=LIVE, api_base_url=GRAPH_LIVE_BASE, login_base_url=GRAPH_LIVE_LOGIN, tenant_id=r["JD_TENANT_ID"], client_id=r["JD_CLIENT_ID"],
        client_secret=None, cert_path=Path(r["JD_CLIENT_CERT_PATH"]), key_path=Path(r["JD_CLIENT_KEY_PATH"]),
        site_host=r.get("JD_SITE_HOST"), site_path=r.get("JD_SITE_PATH"), site_id=r.get("JD_SITE_ID"),
        library_name=r["JD_LIBRARY_NAME"], folder=(r["JD_FOLDER"].strip("/") if "JD_FOLDER" in r else None),
        headings_file=headings, aliases_file=aliases, timeout_s=_timeout(r) or DEFAULT_TIMEOUT_S,
    )
