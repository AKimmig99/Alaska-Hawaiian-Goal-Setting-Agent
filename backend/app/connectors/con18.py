"""CON18 at runtime: the unattended refresh job (cron) can never build a SuccessFactors token provider.

The signing credential (Key Vault "Crypto User", phase B) and the IAS client key (phase A) go only
to the web workload identity. The cron entrypoint calls `startup_check_cron()` first; it refuses to
start if SuccessFactors signing is configured or loaded in the process, and it marks the process so
any provider constructor that runs later refuses too. This module imports nothing from
successfactors/, so the cron side may import it (tests/test_con18.py checks that).
"""

from __future__ import annotations

import os
import sys
from collections.abc import Iterable, Mapping

# Settings that point at a SuccessFactors token credential. Each flow adds its own (phase A: the IAS client key).
CREDENTIAL_ENV = ("SF_KEYVAULT_KEY_ID", "SF_IAS_PRIVATE_KEY_PATH")

_cron = False


class Con18Violation(RuntimeError):
    pass


def startup_check_cron(env: Mapping[str, str] | None = None, modules: Iterable[str] | None = None) -> None:
    global _cron
    env_ = os.environ if env is None else env
    set_ = [n for n in CREDENTIAL_ENV if (env_.get(n) or "").strip()]
    if set_:
        raise Con18Violation(f"CON18: the refresh job must not have {', '.join(set_)}: SuccessFactors token credentials belong to the web identity only.")
    loaded = sorted(m for m in (sys.modules if modules is None else modules) if m.startswith("app.connectors.successfactors"))
    if loaded:
        raise Con18Violation("CON18: SuccessFactors code is loaded in the refresh job.")
    _cron = True


def require_web_process() -> None:
    """Called by every token provider's constructor."""
    if _cron:
        raise Con18Violation("CON18: a SuccessFactors token provider can't be built in the refresh job.")
