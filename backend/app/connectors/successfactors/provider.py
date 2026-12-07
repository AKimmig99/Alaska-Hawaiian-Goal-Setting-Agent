"""The one way the SuccessFactors connector gets a token: a per-user token for a signed-in session.

`SuccessFactorsTokenProvider.get_token(session)`; there is no technical-user path (CON18). Flows
(SF_TOKEN_FLOW, required in live mode, no default): `ias` (Track 1, below and ias_exchange.py) and `saml-keyvault` (the
Track 3 fallback, token.py). Neither flow fixes R98 on its own: see backend/README.md.

Cache rules (the same for every provider):
- keyed by user id AND session id, so one person's token is never handed to another session;
- lifetime capped at min(token expiry, session expiry), less a refresh margin;
- dropped on logout or session end (`end_session`);
- in memory in this process only: never shared, persisted or logged.
"""

from __future__ import annotations

import threading
import time
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass

import httpx

from ...telemetry import span
from ..con18 import require_web_process
from ..errors import ConnectorError, Unavailable
from . import odata
from .ias_exchange import DEFAULT_USER_CLAIM, ExchangedToken, IasClient, check_subject, exchange

REFRESH_EARLY_S = 600
STUB_SESSION_TTL_S = 8 * 3600
FLOWS = ("ias", "saml-keyvault")


@dataclass(frozen=True)
class SfSession:
    """A signed-in person's session. `expires_at` is epoch seconds."""

    user_id: str
    session_id: str
    expires_at: float

    @classmethod
    def stub(cls, user_id: str, now: float | None = None) -> SfSession:
        """Placeholder until SSO (LLD-01): the demo has no real session, so each person gets a fixed
        one. Replaced by the real session's id and expiry when sign-in is wired.

        TODO(LLD-01): the session id is fixed per person (`stub-<user>`), so a stub session never ends
        and two browsers of one person share a cache entry. Mock mode only: SuccessFactorsAccess.client
        refuses it when live (tests/test_sf_token_provider.py), so it can't survive into the SSO wiring."""
        return cls(user_id, f"stub-{user_id}", (time.time() if now is None else now) + STUB_SESSION_TTL_S)

    def expired(self, now: float) -> bool:
        return self.expires_at <= now


class TokenCache:
    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self.clock = clock
        self._lock = threading.Lock()
        self._tokens: dict[tuple[str, str], tuple[str, float]] = {}

    def get(self, session: SfSession) -> str | None:
        key = (session.user_id, session.session_id)
        with self._lock:
            hit = self._tokens.get(key)
            if hit and hit[1] > self.clock() and not session.expired(self.clock()):
                return hit[0]
            self._tokens.pop(key, None)
            return None

    def put(self, session: SfSession, token: str, expires_in: float, margin_s: float = REFRESH_EARLY_S) -> None:
        until = min(self.clock() + max(0.0, expires_in - margin_s), session.expires_at)
        with self._lock:
            self._tokens[(session.user_id, session.session_id)] = (token, until)

    def drop(self, session: SfSession) -> None:
        with self._lock:
            self._tokens.pop((session.user_id, session.session_id), None)

    def end_session(self, session_id: str) -> None:
        with self._lock:
            for key in [k for k in self._tokens if k[1] == session_id]:
                del self._tokens[key]

    def clear(self) -> None:
        with self._lock:
            self._tokens.clear()


class SuccessFactorsTokenProvider(ABC):
    flow: str

    def __init__(self, *, mode: str) -> None:
        require_web_process()  # CON18
        self.mode = mode  # mock | live: marks demo rows apart from real ones in spans and the audit log

    @abstractmethod
    def get_token(self, session: SfSession) -> str:
        """The signed-in person's SuccessFactors access token."""

    @abstractmethod
    def invalidate(self, session: SfSession) -> None:
        """Forget this session's token (SuccessFactors refused it)."""

    @abstractmethod
    def end_session(self, session_id: str) -> None:
        """Logout or session end: forget every token of the session."""

    def exchange_span(self):
        """The span, and so the audit row, of one token exchange (not a cache hit), for every flow:
        flow, mode, outcome (set by the caller), duration and error class. Nothing about the person."""
        return span("sf.token_exchange", {"app.sf_flow": self.flow, "app.sf_mode": self.mode}, audit="sf_token_exchange", audit_on_error=True)

    def for_session(self, session: SfSession) -> BoundToken:
        return BoundToken(self, session)


class BoundToken:
    """What SuccessFactorsClient holds: one session's view of the provider."""

    def __init__(self, provider: SuccessFactorsTokenProvider, session: SfSession) -> None:
        self.provider = provider
        self.session = session

    def token(self) -> str:
        return self.provider.get_token(self.session)

    def invalidate(self) -> None:
        self.provider.invalidate(self.session)


# Gives the person's IAS token (their id_token) for a session, or None if the session has none. In
# phase A2 this is the signed-in session's store; until then there is none (see web.py).
UserTokenSource = Callable[[SfSession], "str | None"]

_REFUSED = {"no-token": "no_token", "bad-token-type": "no_token", "not-jwt": "not_jwt", "subject_mismatch": "subject_mismatch"}


class IasPrincipalPropagationProvider(SuccessFactorsTokenProvider):
    """Track 1, phase A: IAS principal propagation (ias_exchange.py). Trades the signed-in person's IAS
    token for a SuccessFactors token with a private-key JWT, and caches it by the rules above.

    Holds the app's IAS private key, so like every provider it is built only by the web process (CON18).
    It can only act for a session whose IAS token the app holds: there is no key here that mints a
    token for anyone else, which is what separates it from the saml-keyvault fallback (R98).
    """

    flow = "ias"

    def __init__(self, http: httpx.Client, ias: IasClient, user_tokens: UserTokenSource, cache: TokenCache | None = None, user_claim: str = DEFAULT_USER_CLAIM, mode: str = "live") -> None:
        super().__init__(mode=mode)
        self.user_claim = user_claim
        self.http = http
        self.ias = ias
        self.user_tokens = user_tokens
        self.cache = cache or TokenCache()

    def get_token(self, session: SfSession) -> str:
        if not odata.USER_ID.match(session.user_id):
            raise ConnectorError("successfactors", None, "bad-user-id", "not a SuccessFactors user id")
        hit = self.cache.get(session)
        if hit:
            return hit
        got = self._exchange(session)
        # An IAS token can live as little as a minute: keep the refresh margin inside its lifetime.
        lifetime = got.lifetime_s or 0.0
        self.cache.put(session, got.access_token, lifetime, margin_s=min(REFRESH_EARLY_S, lifetime * 0.1))
        return got.access_token

    def invalidate(self, session: SfSession) -> None:
        self.cache.drop(session)

    def end_session(self, session_id: str) -> None:
        self.cache.end_session(session_id)

    def _exchange(self, session: SfSession) -> ExchangedToken:
        """One token exchange. Its span, and the audit row written from it, carry the flow, mode, outcome and
        duration, nothing else."""
        with self.exchange_span() as sp:
            outcome = "error"
            try:
                user_token = self.user_tokens(session)
                if not user_token:
                    outcome = "no_user_token"
                    raise ConnectorError("successfactors", None, "no-ias-token", "this session holds no IAS token to exchange")
                # The token must be for the person this session is: checked on the input token (before IAS
                # is called) and on the result, so a session can never carry another person's access.
                check_subject(user_token, self.user_claim, session.user_id)
                got = exchange(self.http, self.ias, user_token, now=self.cache.clock)
                check_subject(got.access_token, self.user_claim, session.user_id)
                outcome = "issued"
                return got
            except Unavailable:
                outcome = "unavailable"
                raise
            except ConnectorError as e:
                if outcome == "error":
                    outcome = _REFUSED.get(e.code, "refused")
                raise
            finally:
                sp.set("app.token_outcome", outcome)
