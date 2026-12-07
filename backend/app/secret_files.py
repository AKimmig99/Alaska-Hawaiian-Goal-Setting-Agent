"""Secrets as files: `NAME_FILE` is the path of a mounted secret (Key Vault CSI, Kubernetes Secret).

- `NAME_FILE` set, `NAME` unset: the file's content.
- Both set: refused. A leftover value in the environment is still in /proc/<pid>/environ, so the file doesn't "win".
- `NAME` alone (the secret in the environment) by `GOAL_COACH_ENV`: local allows it, demo allows it with a
  warning that names the variable, nonprod and production refuse it.
This module reads no `.env` file and holds no value; messages name variables, never values.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from pathlib import Path

log = logging.getLogger("goal_coach.secrets")

ENVIRONMENTS = ("local", "demo", "nonprod", "production")
DEFAULT_ENV = "local"


class SecretConfigError(ValueError):
    """A secret file can't be read, or is empty. The message names the variable, never a value."""


def app_env(env: Mapping[str, str]) -> str:
    """GOAL_COACH_ENV: local (default) | demo | nonprod | production. Anything else is a config error."""
    value = (env.get("GOAL_COACH_ENV") or "").strip().lower() or DEFAULT_ENV
    if value not in ENVIRONMENTS:
        raise SecretConfigError(f"GOAL_COACH_ENV must be one of {', '.join(ENVIRONMENTS)}.")
    return value


def read_secret(env: Mapping[str, str], name: str) -> str | None:
    """The secret `name` from `name_FILE` or, where the environment allows it, from `name`; None when unset."""
    path = (env.get(f"{name}_FILE") or "").strip()
    direct = (env.get(name) or "").strip()
    if path and direct:
        raise SecretConfigError(f"Set {name} or {name}_FILE, not both.")
    if path:
        try:
            value = Path(path).read_text(encoding="utf-8").strip()
        except OSError:
            raise SecretConfigError(f"{name}_FILE can't be read.") from None
        if not value:
            raise SecretConfigError(f"{name}_FILE is empty.")
        return value
    if not direct:
        return None
    where = app_env(env)
    if where in ("nonprod", "production"):
        raise SecretConfigError(f"{name} is set in the environment, which {where} refuses: mount the secret as a file and set {name}_FILE.")
    if where == "demo":
        log.warning("%s is set in the environment in demo: mount the secret as a file and set %s_FILE instead.", name, name)
    return direct


# Variables that would hand the Azure SDK a secret from the environment (a client secret, a certificate's password).
AZURE_SECRET_ENV = ("AZURE_CLIENT_SECRET", "AZURE_CLIENT_CERTIFICATE_PASSWORD", "AZURE_PASSWORD")


def check_azure_env(env: Mapping[str, str]) -> None:
    """Outside local, refuse to start if an Azure credential secret is in the environment. The workload
    identity variables (AZURE_CLIENT_ID, AZURE_TENANT_ID, AZURE_FEDERATED_TOKEN_FILE) are not secrets and stay allowed."""
    if app_env(env) == DEFAULT_ENV:
        return
    found = [n for n in AZURE_SECRET_ENV if (env.get(n) or "").strip()]
    if found:
        raise SecretConfigError(f"{', '.join(found)} must not be set outside local: the app signs with its workload identity (a federated token file), not a secret.")
