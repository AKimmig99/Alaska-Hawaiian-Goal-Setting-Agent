"""The one place a Key Vault signing key is built.

CON18's real guard is the cron check (`con18.startup_check_cron`: no SuccessFactors module loaded, no
credential setting present, and every provider constructor refuses in a cron-marked process). This module is
a narrower, honest second line: exactly two callers may use it, the web connector (`web.py`) and the
`sf:poc` harness (`app/sfpoc/auth.py`, a person-run tool, never the cron job). A structural test
(tests/test_sf_token_provider.py) fails if any other module imports it.
"""

from __future__ import annotations

from .signing import KeyVaultKey, SigningKey


def keyvault_signing_key(key_id: str, cert_pem: bytes) -> SigningKey:
    """The Key Vault key (its private half never leaves the vault) and its public certificate."""
    return SigningKey(KeyVaultKey(key_id), cert_pem)
