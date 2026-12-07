"""Track 1 phase A: the IAS principal-propagation provider behind the shared SuccessFactorsTokenProvider
interface, run against the fake IAS (app/connectors/successfactors/ias_fake.py) and a fake SuccessFactors.

The fake only proves we match our own reading of SAP's docs; what a real IAS does is on the PR's
"to confirm" list. Nothing here touches the network. The cache rules are Track 3's (provider.py); the
cases below are the IAS flow's side of them. R98: this flow holds no key that signs for anyone else."""

from __future__ import annotations

import re
import os
import time
from urllib.parse import parse_qs

import httpx
import pytest

from app.connectors import config, con18
from app.connectors.errors import ConnectorConfigError, ConnectorError, Unavailable
from app.connectors.successfactors.ias_exchange import IasClient, jwt_claims
from app.connectors.successfactors.provider import REFRESH_EARLY_S, IasPrincipalPropagationProvider, SfSession, TokenCache
from app.connectors.successfactors.web import SuccessFactorsAccess
from app.sfpoc import fakes

SUBJECTS = {"noor": fakes.SUBJECT, "ken": "ken-ias-subject", "arjun-batra": "arjun-ias-subject"}


class Clock:
    def __init__(self) -> None:
        self.now = 1_000_000.0

    def __call__(self) -> float:
        return self.now


class Rig:
    def __init__(self, access_ttl_s: int = 3600, **fake_kw) -> None:
        self.clock = Clock()
        self.world = fakes.make_world(**fake_kw)
        self.world.ias.clock = self.clock
        self.world.ias.access_ttl_s = access_ttl_s
        self.world.ias.users.update({SUBJECTS["ken"]: "ken", SUBJECTS["arjun-batra"]: "arjun-batra"})
        self.asked: list[SfSession] = []
        self.ias = IasClient(fakes.IAS_URL, fakes.CLIENT_ID, self.world.key, fakes.DEPENDENCY)
        self.provider = IasPrincipalPropagationProvider(self.world.ias_http, self.ias, self.user_token, TokenCache(self.clock))

    def user_token(self, session: SfSession) -> str:
        self.asked.append(session)
        return self.world.ias.id_token_for(SUBJECTS[session.user_id], fakes.CLIENT_ID)

    def session(self, user: str = "noor", sid: str = "s1", ttl: float = 3600.0) -> SfSession:
        return SfSession(user, sid, self.clock.now + ttl)

    @property
    def exchanges(self) -> int:
        return sum(1 for r in self.world.ias.requests if r.method == "POST")


def form_of(request: httpx.Request) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(request.content.decode()).items()}


# -- the exchange, through the interface ------------------------------------------------------------------

def test_the_provider_exchanges_the_sessions_ias_token_for_that_persons_token():
    rig = Rig()
    s = rig.session("ken", "s-ken")
    token = rig.provider.get_token(s)
    assert rig.provider.flow == "ias" and rig.asked == [s]
    form = form_of(rig.world.ias.requests[0])
    assert jwt_claims(form["assertion"])["sub"] == SUBJECTS["ken"]
    assert jwt_claims(token)["sub"] == SUBJECTS["ken"] and rig.world.ias.issued[token] == "ken"
    assert "client_secret" not in form


def test_a_second_users_session_never_gets_the_first_users_token():
    rig = Rig()
    first = rig.provider.get_token(rig.session("noor", "s-noor"))
    second = rig.provider.get_token(rig.session("ken", "s-ken"))
    assert first != second and rig.exchanges == 2
    # Same session id, different person: still not shared (the key is the pair).
    other = rig.provider.get_token(rig.session("arjun-batra", "s-noor"))
    assert other not in (first, second) and rig.exchanges == 3
    # Same person, a different session: its own exchange, not the other session's token.
    again = rig.provider.get_token(rig.session("noor", "s-noor-2"))
    assert again not in (first, second, other) and rig.exchanges == 4
    # Each keeps its own with no further exchange, and each token names its own person at SuccessFactors.
    assert rig.provider.get_token(rig.session("noor", "s-noor")) == first
    assert rig.provider.get_token(rig.session("ken", "s-ken")) == second
    assert rig.exchanges == 4
    assert [rig.world.ias.issued[t] for t in (first, second, other, again)] == ["noor", "ken", "arjun-batra", "noor"]


def test_the_cache_lifetime_is_the_shorter_of_the_token_and_the_session():
    rig = Rig()
    s = rig.session(ttl=900)  # the session ends in 15 minutes; the token would last an hour
    rig.provider.get_token(s)
    rig.clock.now += 899
    rig.provider.get_token(s)
    assert rig.exchanges == 1
    rig.clock.now += 2  # the session has ended: never served from the cache
    rig.provider.get_token(rig.session(ttl=900))
    assert rig.exchanges == 2

    rig = Rig()
    s = rig.session(ttl=86400)
    rig.provider.get_token(s)
    rig.clock.now += 3600 - 360 - 1  # the token's hour, less its 10% margin (360 s: shorter than REFRESH_EARLY_S)
    rig.provider.get_token(s)
    assert rig.exchanges == 1
    rig.clock.now += 2
    rig.provider.get_token(s)
    assert rig.exchanges == 2


def test_a_short_lived_ias_token_is_still_cached_for_most_of_its_life():
    rig = Rig(access_ttl_s=120)  # IAS allows access tokens as short as a minute: a fixed 10-minute margin would cache nothing
    s = rig.session()
    rig.provider.get_token(s)
    rig.clock.now += 100
    rig.provider.get_token(s)
    assert rig.exchanges == 1
    rig.clock.now += 13  # past 120 - 12
    rig.provider.get_token(s)
    assert rig.exchanges == 2
    assert REFRESH_EARLY_S == 600  # the margin Track 3's flows keep: only a lifetime under ~100 minutes shrinks it


def test_logout_drops_every_token_of_the_session_and_nothing_else():
    rig = Rig()
    a, b = rig.session("noor", "s1"), rig.session("ken", "s2")
    rig.provider.get_token(a)
    rig.provider.get_token(b)
    rig.provider.end_session("s1")
    rig.provider.get_token(b)
    assert rig.exchanges == 2
    rig.provider.get_token(a)
    assert rig.exchanges == 3


def test_invalidate_forgets_one_sessions_token():
    rig = Rig()
    s = rig.session()
    rig.provider.get_token(s)
    rig.provider.invalidate(s)
    rig.provider.get_token(s)
    assert rig.exchanges == 2


# -- failures are never cached and never carry a token -------------------------------------------------------

def test_a_session_with_no_ias_token_fails_closed_without_calling_ias():
    rig = Rig()
    provider = IasPrincipalPropagationProvider(rig.world.ias_http, rig.ias, lambda s: None, TokenCache(rig.clock))
    with pytest.raises(ConnectorError) as e:
        provider.get_token(rig.session())
    assert e.value.code == "no-ias-token" and rig.world.ias.requests == []


def test_a_refused_unavailable_or_opaque_exchange_is_not_cached():
    rig = Rig()
    s = rig.session()
    rig.world.ias.inject("/oauth2/token", httpx.Response(400, json={"error": "invalid_grant"}))
    with pytest.raises(ConnectorError) as e:
        rig.provider.get_token(s)
    assert e.value.code == "invalid_grant" and not isinstance(e.value, Unavailable)
    rig.world.ias.inject("/oauth2/token", httpx.Response(503))
    with pytest.raises(Unavailable):
        rig.provider.get_token(s)
    rig.provider.get_token(s)  # each failure left nothing behind: this one exchanges and succeeds
    assert rig.exchanges == 3 and rig.provider.cache.get(s) is not None

    opaque = Rig(opaque_access_tokens=True)
    with pytest.raises(ConnectorError) as e2:
        opaque.provider.get_token(opaque.session())
    assert e2.value.code == "not-jwt" and opaque.provider.cache.get(opaque.session()) is None


def test_a_token_with_no_lifetime_is_not_cached():
    from app.connectors.successfactors.ias_exchange import sign_jwt

    rig = Rig()
    s = rig.session()
    bare = sign_jwt(rig.world.key, {"login_name": "noor"})  # a JWT with neither exp nor iat, and no expires_in
    rig.world.ias.inject("/oauth2/token", httpx.Response(200, json={"access_token": bare, "token_type": "Bearer"}))
    assert rig.provider.get_token(s) == bare
    assert rig.provider.cache.get(s) is None


def test_a_bad_user_id_is_refused_before_anything_is_sent():
    rig = Rig()
    with pytest.raises(ConnectorError) as e:
        rig.provider.get_token(SfSession("bad id'", "s", rig.clock.now + 60))
    assert e.value.code == "bad-user-id" and rig.world.ias.requests == [] and rig.asked == []


# -- CON18 ----------------------------------------------------------------------------------------------------

def test_the_cron_process_cannot_construct_an_ias_provider_or_hold_the_ias_key(monkeypatch):
    monkeypatch.setattr(con18, "_cron", False)
    rig = Rig()
    with pytest.raises(con18.Con18Violation, match="SF_IAS_PRIVATE_KEY_PATH"):
        con18.startup_check_cron(env={"SF_IAS_PRIVATE_KEY_PATH": "/keys/ias.pem"}, modules=[])
    assert con18._cron is False
    con18.startup_check_cron(env={}, modules=[])  # the cron entrypoint's check passes with neither, and marks the process
    with pytest.raises(con18.Con18Violation):
        IasPrincipalPropagationProvider(rig.world.ias_http, rig.ias, lambda s: None)


# -- config and the web wiring -------------------------------------------------------------------------------

def live_ias_env(monkeypatch, tmp_path, world: fakes.FakeWorld) -> dict:
    (tmp_path / "ias.pem").write_bytes(world.pem())
    env = {
        "SF_MODE": "live", "SF_API_BASE_URL": "https://" + fakes.SF_HOST, "SF_COMPANY_ID": "POCCO", "SF_TOKEN_FLOW": "ias",
        "SF_IAS_URL": fakes.IAS_URL, "SF_IAS_CLIENT_ID": fakes.CLIENT_ID, "SF_IAS_PRIVATE_KEY_PATH": str(tmp_path / "ias.pem"),
        "SF_IAS_DEPENDENCY_NAME": fakes.DEPENDENCY, "SF_PLAN_YEARS": "7:2027", "SF_INITIATIVES_PROPERTY": "none", "SF_GOAL_PLAN_IDS": "7",
    }
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    return env


def test_the_ias_flow_needs_no_saml_settings_and_no_secret(monkeypatch, tmp_path):
    world = fakes.make_world()
    env = live_ias_env(monkeypatch, tmp_path, world)  # no SF_CLIENT_ID, SF_SAML_*, SF_KEYVAULT_KEY_ID
    cfg = config.load_sf(os.environ)
    assert cfg.token_flow == "ias" and cfg.ias_dependency_name == fakes.DEPENDENCY and cfg.keyvault_key_id is None and cfg.cert_path is None
    assert fakes.CLIENT_ID not in repr(cfg) and str(tmp_path / "ias.pem") not in repr(cfg)
    assert not [k for k in env if "SECRET" in k]
    for name in ("SF_IAS_URL", "SF_IAS_CLIENT_ID", "SF_IAS_PRIVATE_KEY_PATH", "SF_IAS_DEPENDENCY_NAME"):
        with pytest.raises(ConnectorConfigError, match=name):
            config.load_sf({k: v for k, v in env.items() if k != name})
    with pytest.raises(ConnectorConfigError, match="https://"):
        config.load_sf({**env, "SF_IAS_URL": "http://insecure.invalid"})
    with pytest.raises(ConnectorConfigError, match="SF_IAS_DEPENDENCY_NAME"):
        config.load_sf({**env, "SF_IAS_DEPENDENCY_NAME": "has space"})


def test_the_web_builder_wires_the_ias_provider_and_reads_goals_as_the_signed_in_person(monkeypatch, tmp_path):
    world = fakes.make_world()
    live_ias_env(monkeypatch, tmp_path, world)
    cfg = config.load_sf(os.environ)
    tokens_for = lambda s: world.ias.id_token_for(fakes.SUBJECT, fakes.CLIENT_ID)  # noqa: E731
    acc = SuccessFactorsAccess(cfg, current_year=2027, wrap=lambda t, name: httpx.MockTransport(world.sf), ias_http=world.ias_http, user_tokens=tokens_for)
    try:
        assert acc.tokens.flow == "ias" and acc.key is None and acc.fake is None
        live_session = SfSession("noor", "s-noor", time.time() + 3600)  # live refuses the mock-only stub session
        goals = acc.client("noor", live_session).goals(7, "noor")
        assert goals  # read through the real client with the exchanged token
        bearer = {r.headers["authorization"].removeprefix("Bearer ") for r in world.sf.requests}
        assert bearer and bearer <= set(world.ias.issued)  # SuccessFactors only ever saw tokens IAS issued
        with pytest.raises(ConnectorConfigError, match="stub session is mock-only"):
            acc.client("noor")
        # A 401 from SuccessFactors drops the token and exchanges once more, as for every flow.
        world.sf.expire_tokens()
        acc.client("noor", live_session).goals(7, "noor")
        assert sum(1 for r in world.ias.requests if r.method == "POST") == 2
    finally:
        acc.close()


def test_until_sign_in_through_ias_exists_a_live_read_fails_closed_per_request(monkeypatch, tmp_path):
    world = fakes.make_world()
    live_ias_env(monkeypatch, tmp_path, world)
    acc = SuccessFactorsAccess(config.load_sf(os.environ), current_year=2027, wrap=lambda t, name: httpx.MockTransport(world.sf), ias_http=world.ias_http)
    try:
        with pytest.raises(ConnectorError) as e:
            acc.client("noor", SfSession("noor", "s1", time.time() + 3600)).goals(7, "noor")
        assert e.value.code == "no-ias-token" and world.ias.requests == [] and world.sf.requests == []
    finally:
        acc.close()


def test_a_missing_or_bad_key_file_stops_startup_naming_the_setting(monkeypatch, tmp_path):
    world = fakes.make_world()
    live_ias_env(monkeypatch, tmp_path, world)
    cfg = config.load_sf(os.environ)
    (tmp_path / "ias.pem").write_text("-----BEGIN PRIVATE KEY-----\nCANARYkeybody\n-----END PRIVATE KEY-----\n")
    with pytest.raises(ConnectorConfigError, match="SF_IAS_PRIVATE_KEY_PATH") as e:
        SuccessFactorsAccess(cfg, current_year=2027, ias_http=world.ias_http)
    assert "CANARYkeybody" not in str(e.value)


# -- the audit event (provider-neutral, Track 3's) -------------------------------------------------------------

def test_an_ias_exchange_writes_the_shared_audit_event_with_flow_ias(tmp_path):
    import json
    import sqlite3

    from fastapi.testclient import TestClient

    from app.settings import Settings
    from app.telemetry import allowlist
    from app.web import create_app

    with TestClient(create_app(Settings(db_url=f"sqlite:///{tmp_path}/t.db", dist_dir=None, scripted_delay=False))):
        rig = Rig()
        s = rig.session()
        rig.provider.get_token(s)
        rig.provider.get_token(s)  # a cache hit is not an exchange: no second event
        with pytest.raises(ConnectorError):
            IasPrincipalPropagationProvider(rig.world.ias_http, rig.ias, lambda x: None, TokenCache(rig.clock)).get_token(rig.session("ken", "s2"))  # no IAS token
        rig.world.ias.inject("/oauth2/token", httpx.Response(400, json={"error": "invalid_grant"}))
        with pytest.raises(ConnectorError):
            rig.provider.get_token(rig.session("ken", "s3"))
    con = sqlite3.connect(tmp_path / "t.db")
    rows = [(r[3], json.loads(r[4])) for r in con.execute("SELECT * FROM audit_events WHERE event_type = 'sf_token_exchange' ORDER BY id")]
    con.close()
    assert [a["app.token_outcome"] for _, a in rows] == ["issued", "no_user_token", "refused"]
    allow = allowlist.load()
    for sid, a in rows:
        assert sid is None and a["app.sf_flow"] == "ias" and isinstance(a["app.duration_ms"], int)
        assert set(a) <= {"app.sf_flow", "app.sf_mode", "app.token_outcome", "app.duration_ms", "error.type"} and a["app.sf_mode"] == "live"
        assert allow.span_violation(allow.audit_events["sf_token_exchange"], a) is None
        assert not re.search(r"\b(noor|ken)\b", json.dumps(a))


# -- the token must be for the session's person ----------------------------------------------------------------

def test_a_token_that_names_someone_else_is_refused_and_never_cached_or_returned():
    rig = Rig()
    rig.world.ias.access_user_override = "ken"  # IAS issues the exchange for noor's session a token for ken
    s = rig.session("noor", "s-noor")
    with pytest.raises(ConnectorError) as e:
        rig.provider.get_token(s)
    assert e.value.code == "subject_mismatch" and rig.exchanges == 1 and not re.search(r"\bken\b", str(e.value))
    assert rig.provider.cache.get(s) is None
    rig.world.ias.access_user_override = None
    assert rig.provider.get_token(s) and rig.exchanges == 2  # nothing was left behind by the refusal


def test_a_session_holding_another_persons_ias_token_is_refused_before_ias_is_called():
    rig = Rig()
    provider = IasPrincipalPropagationProvider(rig.world.ias_http, rig.ias, lambda s: rig.world.ias.id_token_for(SUBJECTS["ken"], fakes.CLIENT_ID), TokenCache(rig.clock))
    with pytest.raises(ConnectorError) as e:
        provider.get_token(rig.session("noor", "s1"))  # noor's session, ken's id_token
    assert e.value.code == "subject_mismatch" and rig.world.ias.requests == []


def test_a_token_with_no_user_claim_is_refused_and_the_claim_name_is_configurable():
    from app.connectors.successfactors.ias_exchange import check_subject, sign_jwt

    rig = Rig()
    bare = sign_jwt(rig.world.key, {"sub": "noor"})  # `sub` isn't the configured claim
    with pytest.raises(ConnectorError) as e:
        check_subject(bare, "login_name", "noor")
    assert e.value.code == "subject_mismatch"
    check_subject(bare, "sub", "noor")  # SF_IAS_USER_CLAIM=sub would accept it
    with pytest.raises(ConnectorError):
        check_subject("not-a-jwt", "sub", "noor")
    provider = IasPrincipalPropagationProvider(rig.world.ias_http, rig.ias, rig.user_token, TokenCache(rig.clock), user_claim="sub")
    with pytest.raises(ConnectorError) as e2:  # the fake's tokens carry sub = the IAS subject, not the SuccessFactors user
        provider.get_token(rig.session("noor", "s1"))
    assert e2.value.code == "subject_mismatch"


def test_the_user_claim_setting_is_validated(monkeypatch, tmp_path):
    world = fakes.make_world()
    env = live_ias_env(monkeypatch, tmp_path, world)
    assert config.load_sf(os.environ).ias_user_claim == "login_name"
    assert config.load_sf({**env, "SF_IAS_USER_CLAIM": "preferred_username"}).ias_user_claim == "preferred_username"
    with pytest.raises(ConnectorConfigError, match="SF_IAS_USER_CLAIM"):
        config.load_sf({**env, "SF_IAS_USER_CLAIM": "has space"})


# -- no-ias-token: not a SuccessFactors refusal ---------------------------------------------------------------

def test_no_ias_token_spends_no_goal_budget_makes_no_call_and_is_not_retried(monkeypatch, tmp_path):
    from app.connectors.successfactors.adapt import CareerRunwayUnavailable

    world = fakes.make_world()
    live_ias_env(monkeypatch, tmp_path, world)
    acc = SuccessFactorsAccess(config.load_sf(os.environ), current_year=2027, wrap=lambda t, name: httpx.MockTransport(world.sf), ias_http=world.ias_http)
    try:
        assert acc.budget is not None
        session = SfSession("noor", "s1", time.time() + 3600)
        for _ in range(acc.budget.per_minute + 5):  # more attempts than the budget allows
            with pytest.raises(ConnectorError) as e:
                acc.client("noor", session).goals(7, "noor")
            assert e.value.code == "no-ias-token"  # never the budget's `local-goal-budget`
        assert len(acc.budget._calls) == 0 and world.sf.requests == [] and world.ias.requests == []
        # The adapter reports it as unavailable with that code, like any connector failure: no model, no fallback is involved.
        from app.connectors.successfactors.adapt import SfCareerRunway

        runway = SfCareerRunway(acc.client("noor", session), caller="noor", live=True, current_year=2027, plan_ids=(7,), plan_years={7: 2027}, cache=acc.cache)
        with pytest.raises(CareerRunwayUnavailable, match="no-ias-token"):
            runway.goals_for("noor")
        assert len(acc.budget._calls) == 0
    finally:
        acc.close()


def test_live_ias_with_the_demo_persona_header_gives_the_sso_message_not_a_token_error(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient

    from app.identity import LIVE_NEEDS_SSO
    from app.settings import Settings
    from app.web import create_app

    live_ias_env(monkeypatch, tmp_path, fakes.make_world())
    app = create_app(Settings(db_url=f"sqlite:///{tmp_path}/t.db", dist_dir=None, scripted_delay=False))
    with TestClient(app) as c:
        for path in ("/api/career-runway/goals", "/api/career-runway/patterns"):
            r = c.get(path, headers={"X-Demo-Persona": "noor"})
            assert r.status_code == 503 and r.json()["detail"] == LIVE_NEEDS_SSO
        sf = next(x for x in c.get("/api/connectors/status").json()["connectors"] if x["id"] == "successfactors")
        assert sf["mode"] == "live"


# -- app.sf_mode on the IAS exchange's span and audit row ----------------------------------------------------------

def test_the_ias_exchange_span_and_audit_row_carry_sf_mode(tmp_path):
    import json
    import sqlite3

    from fastapi.testclient import TestClient
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    from app import telemetry
    from app.settings import Settings
    from app.web import create_app

    with TestClient(create_app(Settings(db_url=f"sqlite:///{tmp_path}/t.db", dist_dir=None, scripted_delay=False))):
        telemetry.init("console", environment="test")
        spans = InMemorySpanExporter()
        telemetry.attach_exporter(spans)
        rig = Rig()
        for mode, sid in (("live", "s1"), ("mock", "s2")):
            IasPrincipalPropagationProvider(rig.world.ias_http, rig.ias, rig.user_token, TokenCache(rig.clock), mode=mode).get_token(rig.session("noor", sid))
    exchanges = [s for s in spans.get_finished_spans() if s.name == "sf.token_exchange"]
    assert [s.attributes["app.sf_mode"] for s in exchanges] == ["live", "mock"]
    con = sqlite3.connect(tmp_path / "t.db")
    rows = [json.loads(r[4]) for r in con.execute("SELECT * FROM audit_events WHERE event_type = 'sf_token_exchange' ORDER BY id")]
    con.close()
    assert [(r["app.sf_flow"], r["app.sf_mode"]) for r in rows] == [("ias", "live"), ("ias", "mock")]
