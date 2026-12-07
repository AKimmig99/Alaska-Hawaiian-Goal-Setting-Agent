"""Passwordless (Entra) login to Azure SQL.

`GOAL_COACH_DB_AUTH` picks how the app logs in to the database:

- `password` (default): whatever the URL says (SQLite needs nothing; SQL Server needs a user and password in the URL, which is a secret:
  outside local it comes from `GOAL_COACH_DB_URL_FILE`, app/secret_files.py).
- `entra`: **no secret anywhere.** The workload's Azure identity logs in. For each new connection the app asks
  `WorkloadIdentityCredential` (and nothing else: no environment, managed-identity, CLI or client-secret credential) for a token on
  `https://database.windows.net/.default` and hands it to ODBC Driver 18 as `SQL_COPT_SS_ACCESS_TOKEN` (1256), the same way
  deploy/scratch/probe does. The token is used only to log in, so a pooled connection outlives it; connections are recycled every 30
  minutes, well inside a token's life, and a new one always gets a fresh token.

In entra mode the URL holds no secret, so it may be a plain setting (`GOAL_COACH_DB_URL`, or a ConfigMap file) even in nonprod and
production, where a URL with a password may not be. That is only safe if it really holds none, so it is refused when it has a password, a
`UID`/`PWD`/`Authentication` option (ODBC refuses an access token alongside them), `Encrypt=no`, or isn't `mssql+pyodbc`.

Nothing here logs a token. A failed token request is reported by exception class only.
"""

from __future__ import annotations

import re
import struct
from collections.abc import Callable, Mapping
from typing import Any

from sqlalchemy import event
from sqlalchemy.engine import Engine
from sqlalchemy.engine.url import URL, make_url

SQL_SCOPE = "https://database.windows.net/.default"
SQL_COPT_SS_ACCESS_TOKEN = 1256  # msodbcsql: pass an Entra access token instead of a user and password
AUTH_MODES = ("password", "entra")
POOL_RECYCLE_S = 1800
# An Entra URL may carry only these query options (case-insensitive): an ALLOW-list, so a key nobody thought of can't smuggle a credential.
# Everything else is refused, notably `odbc_connect` (SQLAlchemy's raw ODBC string, which can hold UID=…;PWD=…), UID, PWD, user, password,
# Authentication, Trusted_Connection, access_token, attrs_before, DSN and FILEDSN (a data source can hold credentials), Server/Database
# (they would override the URL), and `TrustServerCertificate=yes` (a token must not go to a server nobody verified).
ALLOWED_QUERY = frozenset({
    "driver", "encrypt", "trustservercertificate", "connection timeout", "login timeout", "timeout", "applicationintent", "multisubnetfailover",
    "hostnameincertificate", "app", "application name",
})  # fmt: skip


DRIVER = "ODBC Driver 18 for SQL Server"  # the only driver an Entra URL may name: Driver 18 encrypts by default, and the token login is tested on it
# Keys that must never be set at the top level of the final ODBC string in Entra mode (the connection string must carry no credential).
_FINAL_FORBIDDEN = frozenset({"uid", "pwd", "authentication", "dsn", "filedsn", "savefile"})


class DbAuthError(ValueError):
    """The database authentication settings are unusable. Names the variable, never a value."""


def auth_mode(env: Mapping[str, str]) -> str:
    mode = (env.get("GOAL_COACH_DB_AUTH") or "password").strip().lower()
    if mode not in AUTH_MODES:
        raise DbAuthError(f"GOAL_COACH_DB_AUTH must be one of {', '.join(AUTH_MODES)}.")
    return mode


def check_entra_url(url: URL) -> None:
    """Refuse an entra-mode URL that carries a secret or can't work with a token."""
    if url.drivername != "mssql+pyodbc":
        raise DbAuthError("GOAL_COACH_DB_AUTH=entra needs an mssql+pyodbc:// URL (ODBC Driver 18).")
    if url.password or url.username:
        raise DbAuthError("GOAL_COACH_DB_AUTH=entra means no user or password: the URL must not carry one.")
    # An option given twice is refused, whatever the case: SQLAlchemy hands the driver both, in order, and ODBC keywords are case-insensitive
    # with the FIRST occurrence winning, so `encrypt=no&Encrypt=yes` would reach the driver as Encrypt=no. (Checking one of them would be a guess.)
    seen: dict[str, str] = {}
    for key, value in url.query.items():
        folded = key.strip().lower()
        if folded in seen or isinstance(value, (tuple, list)):
            raise DbAuthError(f"GOAL_COACH_DB_AUTH=entra: the URL option {folded} appears more than once (in any case); give each option once.")
        seen[folded] = value
    query = seen
    bad = sorted(k for k in query if k not in ALLOWED_QUERY)
    if bad:
        raise DbAuthError(
            f"GOAL_COACH_DB_AUTH=entra: the URL must not set {', '.join(bad)} (a token login takes no credential in the URL; "
            f"allowed options: {', '.join(sorted(ALLOWED_QUERY))})."
        )
    driver = query.get("driver")
    if driver != DRIVER:
        raise DbAuthError(f"GOAL_COACH_DB_AUTH=entra needs driver={DRIVER.replace(' ', '+')} (and nothing else).")
    if str(query.get("encrypt", "yes")).lower() in ("no", "false", "optional", "0"):
        raise DbAuthError("GOAL_COACH_DB_AUTH=entra needs Encrypt=yes.")
    if str(query.get("trustservercertificate", "no")).lower() in ("yes", "true", "1"):
        raise DbAuthError("GOAL_COACH_DB_AUTH=entra needs TrustServerCertificate=no (or unset): a token must not go to an unverified server.")


def parse_odbc(cstr: str) -> list[tuple[str, str, str]]:
    """An ODBC connection string as (key, value, raw segment) in order. A value may be braced, `{...}`, and may then hold `;` and `=`; a `}` inside is
    written `}}`. Raises DbAuthError on a string it can't read (an unterminated brace, text after a closing brace, a segment with no `=`): the driver
    and this parser must agree on what the string says, so anything ambiguous is refused."""
    out: list[tuple[str, str, str]] = []
    i, n = 0, len(cstr)
    while i < n:
        start = i
        while i < n and cstr[i] != "=" and cstr[i] != ";":
            i += 1
        if i >= n or cstr[i] == ";":
            if cstr[start:i].strip():
                raise DbAuthError("the ODBC connection string has a segment without '='.")
            i += 1
            continue
        key = cstr[start:i].strip()
        i += 1  # past '='
        while i < n and cstr[i] == " ":
            i += 1
        if i < n and cstr[i] == "{":
            i += 1
            value = []
            while True:
                if i >= n:
                    raise DbAuthError("the ODBC connection string has an unterminated '{'.")
                if cstr[i] == "}":
                    if i + 1 < n and cstr[i + 1] == "}":
                        value.append("}")
                        i += 2
                        continue
                    i += 1
                    break
                value.append(cstr[i])
                i += 1
            while i < n and cstr[i] == " ":
                i += 1
            if i < n and cstr[i] != ";":
                raise DbAuthError("the ODBC connection string has text after a closing '}'.")
            val = "".join(value)
        else:
            end = cstr.find(";", i)
            end = n if end < 0 else end
            val = cstr[i:end].strip()
            i = end
        i += 1  # past ';'
        out.append((key, val, cstr[start:min(i, n)]))
    return out


def check_odbc_string(cstr: str) -> list[tuple[str, str, str]]:
    """The final connection string the driver will act on, checked as the driver reads it (keys case-insensitive, braces honoured). This
    does not depend on how the dialect escaped the URL. Refused: a top-level UID, PWD, Authentication (or DSN/FILEDSN/SAVEFILE), a key given
    twice in any case (the driver uses the first, we would otherwise check another), Encrypt off, TrustServerCertificate on, and any driver but
    Driver 18. Returns the parsed segments."""
    parts = parse_odbc(cstr)
    seen: dict[str, str] = {}
    for key, value, _raw in parts:
        folded = key.lower()
        if folded in seen:
            raise DbAuthError(f"GOAL_COACH_DB_AUTH=entra: the connection string sets {folded} more than once (in any case).")
        seen[folded] = value
    bad = sorted(k for k in seen if k in _FINAL_FORBIDDEN)
    if bad:
        raise DbAuthError(f"GOAL_COACH_DB_AUTH=entra: the connection string must not set {', '.join(bad)}.")
    if seen.get("driver") != DRIVER:
        raise DbAuthError(f"GOAL_COACH_DB_AUTH=entra needs DRIVER={{{DRIVER}}}.")
    if seen.get("encrypt", "yes").lower() in ("no", "false", "optional", "0"):
        raise DbAuthError("GOAL_COACH_DB_AUTH=entra needs Encrypt=yes in the connection string.")
    if seen.get("trustservercertificate", "no").lower() in ("yes", "true", "1"):
        raise DbAuthError("GOAL_COACH_DB_AUTH=entra needs TrustServerCertificate=no in the connection string.")
    return parts


def token_struct(token: str) -> bytes:
    """The access token as msodbcsql wants it for SQL_COPT_SS_ACCESS_TOKEN: UTF-16-LE, prefixed with its byte length (a 4-byte
    little-endian unsigned integer)."""
    raw = token.encode("utf-16-le")
    return struct.pack(f"<I{len(raw)}s", len(raw), raw)


def workload_credential():
    from azure.identity import WorkloadIdentityCredential

    return WorkloadIdentityCredential()  # AZURE_CLIENT_ID, AZURE_TENANT_ID, AZURE_FEDERATED_TOKEN_FILE from the workload identity webhook


def entra_connect(credential: Any, cargs: list, cparams: dict) -> None:
    """Called for each new database connection: puts a fresh token in the connect arguments, in place, and only for a connection string that
    passes check_odbc_string (so no token is requested or sent for a string that could log in another way or skip verifying the server)."""
    # SQLAlchemy's pyodbc dialect adds Trusted_Connection=Yes when the URL has no user, and ODBC refuses a token next to it: drop that key
    # (by parsing, so a braced value that happens to contain the text is left alone), then check what is left, which is what the driver will see.
    kept = [raw for key, _value, raw in parse_odbc(cargs[0]) if key.lower() != "trusted_connection"]
    final = "".join(r if r.endswith(";") else r + ";" for r in kept)
    check_odbc_string(final)
    cargs[0] = final
    try:
        token = credential.get_token(SQL_SCOPE).token
    except Exception as e:  # noqa: BLE001 - never let the credential's message (it can name the tenant, client or a token) out
        raise RuntimeError(f"could not get an Entra token for the database ({type(e).__name__})") from None
    cparams["attrs_before"] = {**cparams.get("attrs_before", {}), SQL_COPT_SS_ACCESS_TOKEN: token_struct(token)}


def configure_entra(engine: Engine, credential: Any | None = None) -> None:
    """Make every new connection of `engine` log in with an Entra token (`credential` is for tests; the default is the
    workload identity's credential, built when the first connection is made)."""
    holder: dict[str, Any] = {"credential": credential}

    @event.listens_for(engine, "do_connect")
    def _login(dialect, conn_rec, cargs, cparams):  # noqa: ARG001
        if holder["credential"] is None:
            holder["credential"] = workload_credential()
        entra_connect(holder["credential"], cargs, cparams)


def prepare(url: str | URL, mode: str) -> URL:
    """The parsed URL, checked for `mode`."""
    parsed = make_url(url)
    if mode == "entra":
        check_entra_url(parsed)
    return parsed


Credential = Callable[..., Any]
