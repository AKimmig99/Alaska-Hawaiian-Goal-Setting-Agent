"""Builds per-person SuccessFactors access for the web process. The only place a SuccessFactors
token provider is constructed (CON18): the refresh job never imports this module.

Mock mode: the client's transport is an httpx.MockTransport over the in-process fake, and tokens
are minted by the real SAML signer with a throwaway in-memory key that the fake verifies (SF_TOKEN_FLOW
doesn't apply). Live: the real transport and the flow named by SF_TOKEN_FLOW: `saml-keyvault` signs
with the Key Vault key SF_KEYVAULT_KEY_ID (private key never in this process) and the registered
public certificate SF_SAML_CERT_PATH; `ias` (Track 1) exchanges the person's IAS token at IAS with a
private-key JWT (SF_IAS_*). Until sign-in through IAS exists (phase A2) no session holds an IAS token,
so the ias flow fails closed per request: `no-ias-token`.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from functools import partial
from pathlib import Path

import httpx
from sqlalchemy.engine import Engine

from ...db import take_goal_call
from ..config import SfConfig
from ..errors import ConnectorConfigError
from ..http import live_transport, make_client
from .adapt import ReadCache, SfCareerRunway, SfTeamDirectory
from .client import GoalBudget, SuccessFactorsClient
from .fake import FakeSuccessFactors
from .ias_exchange import IasClient, load_private_key
from .provider import IasPrincipalPropagationProvider, SfSession, SuccessFactorsTokenProvider, UserTokenSource
from .keyvault import keyvault_signing_key
from .signing import SigningKey
from .token import SamlBearerProvider, mock_signing_key

Wrap = Callable[[httpx.BaseTransport, str], httpx.BaseTransport]


def _read(path: Path | None, var: str) -> bytes:
    try:
        assert path is not None
        return path.read_bytes()
    except (OSError, AssertionError) as e:
        raise ConnectorConfigError(f"SuccessFactors is set to live but {var} can't be read.") from e


def no_ias_session(session: SfSession) -> None:
    """Phase A has no sign-in through IAS (phase A2), so no session holds an IAS token yet."""
    return None


class SuccessFactorsAccess:
    def __init__(
        self,
        cfg: SfConfig,
        *,
        current_year: int,
        wrap: Wrap | None = None,
        page_size: int | None = None,
        engine: Engine | None = None,
        key: SigningKey | None = None,
        ias_http: httpx.Client | None = None,
        user_tokens: UserTokenSource = no_ias_session,
    ) -> None:
        self.cfg = cfg
        self.current_year = current_year
        self.fake: FakeSuccessFactors | None = None
        self.ias_http: httpx.Client | None = None
        self.key: SigningKey | None
        self.tokens: SuccessFactorsTokenProvider
        if cfg.live and cfg.token_flow == "ias":
            # `ias_http` and `user_tokens` are for tests (a fake IAS) and, later, the real session store (phase A2).
            assert cfg.ias_url and cfg.ias_client_id and cfg.ias_dependency_name
            ias = IasClient(cfg.ias_url, cfg.ias_client_id, load_private_key(cfg.ias_private_key_path, "SF_IAS_PRIVATE_KEY_PATH"), cfg.ias_dependency_name, cfg.ias_key_id)
            self.ias_http = ias_http or make_client(live_transport(cfg.mode), cfg.ias_url, cfg.timeout_s)
            self.key = None
            transport: httpx.BaseTransport = live_transport(cfg.mode)
            self.tokens = IasPrincipalPropagationProvider(self.ias_http, ias, user_tokens, user_claim=cfg.ias_user_claim, mode=cfg.mode)
        elif cfg.live:
            if key is None:  # `key` is for tests, which sign with LocalTestSigner instead of Key Vault
                assert cfg.keyvault_key_id is not None
                cert_pem = _read(cfg.cert_path, "SF_SAML_CERT_PATH")
                key = keyvault_signing_key(cfg.keyvault_key_id, cert_pem)
            key.check_certificate_matches()
            self.key = key
            transport = live_transport(cfg.mode)
        else:
            self.key = mock_signing_key()
            self.fake = FakeSuccessFactors(base_url=cfg.api_base_url, cert_pem=self.key.cert_pem, company_id=cfg.company_id, client_id=cfg.client_id)
            transport = httpx.MockTransport(self.fake)
        if wrap is not None:
            transport = wrap(transport, "successfactors")
        self.http = make_client(transport, cfg.api_base_url, cfg.timeout_s, headers={"Accept-Encoding": "gzip"})
        if self.key is not None:  # the saml flows (mock and saml-keyvault)
            self.tokens = SamlBearerProvider(
                self.http,
                company_id=cfg.company_id,
                client_id=cfg.client_id,
                issuer=cfg.saml_issuer,
                audience=cfg.saml_audience,
                token_url=f"{cfg.api_base_url}/oauth/token",
                key=self.key,
                mode=cfg.mode,
            )
        self.cache = ReadCache(ttl_s=60.0)
        # Live only (the mock has no budget). With the app's database, the count is shared by every
        # process using it (the web app and connectors:ping); without one, it is this process's.
        self.budget: GoalBudget | None = None
        if cfg.goal_budget_per_min:
            shared = partial(take_goal_call, engine) if engine is not None else None
            self.budget = GoalBudget(cfg.goal_budget_per_min, clock=time.time, shared=shared) if shared else GoalBudget(cfg.goal_budget_per_min)
        self.page_size = page_size

    @property
    def live(self) -> bool:
        return self.cfg.live

    def client(self, user_id: str, session: SfSession | None = None) -> SuccessFactorsClient:
        """A client acting as `user_id`. The web layer passes the signed-in person's session, never
        anyone else's. Without sign-in (the demo) the session is a per-person stub, mock mode only."""
        if session is None:
            if self.live:  # the stub session (fixed id per person) is a mock-mode placeholder for SSO
                raise ConnectorConfigError("A live SuccessFactors read needs the signed-in person's real session; the stub session is mock-only.")
            session = SfSession.stub(user_id)
        if session.user_id != user_id:
            raise ValueError("the session belongs to another person")
        return SuccessFactorsClient(self.http, self.tokens.for_session(session), budget=self.budget, page_size=self.page_size, initiatives_property=self.cfg.initiatives_property, job_code_property=self.cfg.user_job_code_property, career_step_property=self.cfg.user_career_step_property)

    def end_session(self, session_id: str) -> None:
        """Logout or session end: forget the session's tokens."""
        self.tokens.end_session(session_id)

    def career_runway(self, user_id: str, session: SfSession | None = None) -> SfCareerRunway:
        return SfCareerRunway(
            self.client(user_id, session),
            caller=user_id,
            live=self.live,
            current_year=self.current_year,
            plan_ids=self.cfg.goal_plan_ids,
            plan_years=self.cfg.plan_years,
            cache=self.cache,
            goal_fields=self.cfg.existing_goals_fields,
        )

    def directory(self, user_id: str, session: SfSession | None = None) -> SfTeamDirectory:
        return SfTeamDirectory(self.client(user_id, session), caller=user_id, cache=self.cache)

    def close(self) -> None:
        self.http.close()
        if self.ias_http is not None:
            self.ias_http.close()
