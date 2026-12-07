"""The SuccessFactors client, token signer and OData parsing, run against the fake (no network)."""

from __future__ import annotations

import base64
from dataclasses import replace
from datetime import date, datetime, timezone
from functools import partial
from urllib.parse import parse_qs

import httpx
import pytest
from lxml import etree
from signxml import XMLVerifier

from app.connectors.config import load_sf
from app.db import take_goal_call
from conftest import migrated_engine
from app.connectors.errors import ConnectorError, RateLimited, Unavailable
from app.connectors.http import make_client
from app.connectors.successfactors import odata
from app.connectors.successfactors.client import GOAL_SELECT, USER_SELECT, GoalBudget, SuccessFactorsClient, chain_select
from app.connectors.successfactors.domain import NewGoal
from app.connectors.successfactors.fake import FakeSuccessFactors
from app.connectors.successfactors.web import SuccessFactorsAccess
from app.connectors.successfactors.provider import SfSession
from app.connectors.successfactors.token import GRANT, SAML, SamlBearerProvider, mock_signing_key

BASE = "https://api-sf.test.invalid"


class Rig:
    def __init__(self, page_size: int | None = None) -> None:
        self.key = mock_signing_key()
        self.fake = FakeSuccessFactors(base_url=BASE, cert_pem=self.key.cert_pem, company_id="CO", client_id="key")
        self.requests: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            return self.fake(request)

        self.http = make_client(httpx.MockTransport(handler), BASE, 5)
        self.provider = SamlBearerProvider(self.http, company_id="CO", client_id="key", issuer="goal-coach", audience="www.successfactors.com", token_url=f"{BASE}/oauth/token", key=self.key, mode="mock")
        self.sleeps: list[float] = []
        self.page_size = page_size

    def token(self, user: str) -> str:
        return self.provider.get_token(SfSession.stub(user))

    def client(self, user: str = "noor", **kw) -> SuccessFactorsClient:
        return SuccessFactorsClient(self.http, self.provider.for_session(SfSession.stub(user)), sleeper=self.sleeps.append, page_size=self.page_size, **kw)


def err(status: int, code: str, headers: dict | None = None) -> httpx.Response:
    return httpx.Response(status, json={"error": {"code": "X", "message": {"lang": "en-US", "value": f"[{code}]boom"}}}, headers=headers)


# -- OData wire format --------------------------------------------------------------------------

def test_dates_ids_and_error_codes_parse_like_the_guide_says():
    assert odata.parse_date("/Date(1798761600000)/") == date(2027, 1, 1)
    # DateTimeOffset: the offset is in minutes (SAP's example: -0480 is UTC-8).
    sap = odata.parse_datetime("/Date(1392046843000-0480)/")
    assert sap.utcoffset().total_seconds() == -8 * 3600
    assert sap.timestamp() == 1392046843  # the instant is UTC either way
    assert odata.parse_datetime("/Date(1798761600000+0060)/").utcoffset().total_seconds() == 3600
    assert odata.parse_datetime("/Date(1798761600000+330)/").utcoffset().total_seconds() == 5.5 * 3600
    with pytest.raises(ValueError):
        odata.parse_datetime("/Date(1798761600000+1440)/")
    assert odata.parse_date("/Date(-86400000)/") == date(1969, 12, 31)
    assert odata.to_odata_date(date(2027, 1, 1)) == "/Date(1798761600000)/"
    with pytest.raises(ValueError):
        odata.parse_date("2027-01-01")
    assert odata.error_code({"error": {"code": "COE_GENERAL_BAD_REQUEST", "message": {"lang": "en-US", "value": "[COE0018]Invalid"}}}) == ("COE0018", "COE_GENERAL_BAD_REQUEST")
    assert odata.error_code({"error": {"code": "X", "message": {"value": "no code here"}}})[0] == "X"
    assert odata.quote("o'neil") == "'o''neil'"
    assert odata.parse_goal_ref("G7-1001") == (7, 1001) and odata.parse_goal_ref("CR-MOCK-1") is None
    # The function import's key in the guide's example isn't the function's name: read the value.
    assert odata.scalar({"d": {"getDefaultDevGoalPlanTemplateId": 7}}) == 7


# -- reads ----------------------------------------------------------------------------------------

def test_goals_follow_next_links_across_pages():
    rig = Rig(page_size=1)
    goals = rig.client().goals(7, "noor")
    assert [g.id for g in goals] == [1011, 1012]
    pages = [r for r in rig.requests if r.url.path == "/odata/v2/Goal_7"]
    assert len(pages) == 2 and "$skiptoken" in pages[1].url.params
    g = goals[0]
    assert (g.start, g.due, g.state_label) == (date(2027, 1, 1), date(2027, 6, 30), "Not Started")


def test_a_person_sees_their_own_and_their_reports_goals_only():
    rig = Rig()
    assert rig.client("noor").goals(7, "arjun-batra") == []
    assert len(rig.client("ken").goals(7, "noor")) == 2
    assert rig.client("noor").goal(7, 1055) is None  # a peer's goal: 404 -> None


def test_the_manager_chain_comes_back_in_one_call_nearest_first():
    rig = Rig()
    chain = rig.client("noor").manager_chain("noor")
    assert [u.user_id for u in chain] == ["ken", "teodora-hale"]
    assert sum(1 for r in rig.requests if r.url.path.startswith("/odata/v2/User")) == 1
    reports = rig.client("ken").direct_reports("ken")
    assert len(reports) == 13 and all(u.manager_id == "ken" for u in reports)
    assert rig.client("noor").user("noor").manager_id == "ken"


# -- errors and retries ---------------------------------------------------------------------------

def test_expired_token_is_reminted_once_then_fails():
    rig = Rig()
    c = rig.client()
    c.plans()
    rig.fake.expire_tokens()  # the fake now answers LGN0007 for the cached token
    assert c.plans()  # re-minted once and retried
    rig.fake.inject("GET", "GoalPlanTemplate", err(401, "LGN0006"), times=2)
    with pytest.raises(ConnectorError) as e:
        c.plans()
    assert e.value.http_status == 401 and e.value.code == "LGN0006"


def test_any_401_drops_the_token_and_remints_once():
    rig = Rig()
    c = rig.client()
    c.plans()
    mints = lambda: sum(1 for r in rig.requests if r.url.path == "/oauth/token")  # noqa: E731
    assert mints() == 1
    rig.fake.inject("GET", "GoalPlanTemplate", err(401, "LGN0022"))
    assert c.plans() and mints() == 2  # LGN0022 too: dropped, re-minted, retried once
    rig.fake.inject("GET", "GoalPlanTemplate", err(401, "LGN0022"), times=2)
    with pytest.raises(ConnectorError) as e:
        c.plans()
    assert e.value.http_status == 401 and e.value.code == "LGN0022" and mints() == 3


def test_paging_links_are_followed_only_on_the_api_servers_origin():
    rig = Rig()
    page = {"d": {"results": [], "__next": "https://elsewhere.example/odata/v2/Goal_7?$skiptoken=1"}}
    rig.fake.inject("GET", "Goal_7", httpx.Response(200, json=page))
    with pytest.raises(ConnectorError) as e:
        rig.client().goals(7, "noor")
    assert e.value.code == "foreign-next-link"
    assert not any(r.url.host == "elsewhere.example" for r in rig.requests)


def test_the_goal_budget_is_safe_across_threads():
    import threading

    budget = GoalBudget(50, clock=lambda: 0.0)
    refused: list[int] = []

    def take() -> None:
        try:
            budget.take()
        except RateLimited:
            refused.append(1)

    threads = [threading.Thread(target=take) for _ in range(80)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(refused) == 30


def test_the_signing_key_never_prints_its_pem():
    key = mock_signing_key()
    text = repr(key) + str(key)
    assert "BEGIN" not in text and key.key.decode().splitlines()[1] not in text


def test_an_unreadable_reply_is_unavailable_not_a_crash(client):
    from app.connectors.successfactors.adapt import CareerRunwayUnavailable, guard

    with pytest.raises(CareerRunwayUnavailable):
        guard(lambda: odata.entity({"d": {"results": []}}))  # ValueError inside
    acc = client.app.state.connectors.sf
    acc.fake.inject("GET", "GoalPlanTemplate", httpx.Response(200, json={"not": "odata"}), times=5)
    acc.cache.clear()
    r = client.get("/api/career-runway/goals", headers={"X-Demo-Persona": "noor"})
    assert r.status_code == 503


def test_500_is_never_retried_but_other_5xx_back_off():
    rig = Rig()
    c = rig.client()
    rig.fake.inject("GET", "GoalPlanTemplate", err(500, "COE0019"))
    with pytest.raises(Unavailable):
        c.plans()
    assert rig.sleeps == []
    rig.fake.inject("GET", "GoalPlanTemplate", err(502, "COE0019"))
    assert c.plans() and len(rig.sleeps) == 1


def test_429_waits_briefly_or_gives_up():
    rig = Rig()
    c = rig.client()
    rig.fake.inject("GET", "GoalPlanTemplate", err(429, "RateLimitExceeded", {"Retry-After": "2"}))
    assert c.plans() and rig.sleeps == [2.0]
    rig.fake.inject("GET", "GoalPlanTemplate", err(429, "RateLimitExceeded", {"Retry-After": "120"}))
    with pytest.raises(RateLimited) as e:
        c.plans()
    assert e.value.retry_after == 120


def test_insert_is_never_retried_and_only_for_yourself():
    rig = Rig()
    c = rig.client()
    new = NewGoal("noor", "Name", "Metric", None, date(2027, 1, 1), date(2027, 6, 30), "Not Started")
    rig.fake.inject("POST", "Goal_7", err(503, "COE0019"))
    with pytest.raises(Unavailable):
        c.create_goal(7, new)
    assert rig.sleeps == [] and sum(1 for r in rig.requests if r.method == "POST" and "Goal_7" in r.url.path) == 1
    created = c.create_goal(7, new)
    assert created.user_id == "noor" and created.name == "Name"
    with pytest.raises(ConnectorError) as e:
        c.create_goal(7, NewGoal("arjun-batra", "x", "y", None, None, date(2027, 12, 31), "Not Started"))
    assert e.value.http_status == 403


def test_the_local_goal_budget_refuses_before_the_tenant_budget_is_spent():
    clock = [0.0]
    budget = GoalBudget(2, clock=lambda: clock[0])
    rig = Rig()
    c = rig.client(budget=budget)
    c.goals(7, "noor")
    c.goals(6, "noor")
    with pytest.raises(RateLimited) as e:
        c.goals(5, "noor")
    assert e.value.code == "local-goal-budget"
    clock[0] = 61.0
    assert c.goals(5, "noor")


def test_bad_user_ids_never_reach_the_wire():
    rig = Rig()
    with pytest.raises(ConnectorError):
        rig.client().goals(7, "x' or 1 eq 1")
    assert not any(r.url.path.startswith("/odata") for r in rig.requests)


# -- the token ------------------------------------------------------------------------------------

def test_the_signed_assertion_carries_what_successfactors_checks():
    rig = Rig()
    rig.token("noor")
    (req,) = [r for r in rig.requests if r.url.path == "/oauth/token"]
    assert req.headers["content-type"].startswith("application/x-www-form-urlencoded")
    form = {k: v[0] for k, v in parse_qs(req.content.decode()).items()}
    assert set(form) == {"company_id", "client_id", "grant_type", "assertion"}
    assert (form["company_id"], form["client_id"], form["grant_type"]) == ("CO", "key", GRANT)
    xml = base64.b64decode(form["assertion"])
    signed = XMLVerifier().verify(xml, x509_cert=rig.key.cert_pem).signed_xml
    ns = {"s": SAML}
    assert signed.findtext("s:Subject/s:NameID", namespaces=ns) == "noor"
    conf = signed.find("s:Subject/s:SubjectConfirmation/s:SubjectConfirmationData", ns)
    assert conf.get("Recipient") == f"{BASE}/oauth/token"
    assert datetime.fromisoformat(conf.get("NotOnOrAfter").replace("Z", "+00:00")) > datetime.now(timezone.utc)
    assert signed.findtext("s:Conditions/s:AudienceRestriction/s:Audience", namespaces=ns) == "www.successfactors.com"
    assert signed.findtext("s:AttributeStatement/s:Attribute[@Name='api_key']/s:AttributeValue", namespaces=ns) == "key"
    root = etree.fromstring(xml)
    assert [etree.QName(c).localname for c in root][:2] == ["Issuer", "Signature"]  # signature right after Issuer


def test_tokens_are_cached_per_person_and_a_bad_signature_is_refused():
    rig = Rig()
    a = rig.token("noor")
    assert rig.token("noor") == a
    assert rig.token("ken") != a
    assert sum(1 for r in rig.requests if r.url.path == "/oauth/token") == 2
    other = Rig()  # a different throwaway key: its signature won't verify against rig's certificate
    other.key = mock_signing_key.__wrapped__()
    p = SamlBearerProvider(rig.http, company_id="CO", client_id="key", issuer="i", audience="www.successfactors.com", token_url=f"{BASE}/oauth/token", key=other.key, mode="mock")
    with pytest.raises(ConnectorError) as e:
        p.get_token(SfSession.stub("noor"))
    assert e.value.http_status == 401


# -- fields asked for, plan years, initiatives, the shared Goal_ budget -----------------------------


def _params(request: httpx.Request) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(request.url.query.decode()).items()}


def test_the_manager_chain_selects_only_the_fields_it_reads():
    rig = Rig()
    chain = rig.client("noor").manager_chain("noor", depth=3)
    (req,) = [r for r in rig.requests if "$expand" in _params(r)]
    sel = _params(req)["$select"]
    assert sel == chain_select(3) and "manager/manager/manager/title" in sel and "status" not in sel
    # What comes back (the fake applies nested $select as OData does) is only what was asked for.
    node = rig.fake(req).json()["d"]
    assert set(node) <= {"__metadata", "userId", "manager"}
    level = 1
    while isinstance(node.get("manager"), dict):
        node = node["manager"]
        assert set(node) - {"__metadata", "manager"} <= set(USER_SELECT.split(",")), level
        level += 1
    assert [u.user_id for u in chain] == ["ken", "teodora-hale"] and chain[0].title


def test_a_single_goal_read_selects_its_fields():
    rig = Rig()
    goal = rig.client("noor").goals(7, "noor")[0]
    rig.client("noor").goal(7, goal.id)
    assert _params(rig.requests[-1])["$select"] == GOAL_SELECT


def test_initiatives_are_read_only_from_the_named_property():
    rig = Rig()
    rig.fake.goals[7] = [dict(g, cust_initiatives="Be Best in Class Operators, Invest in our People and Culture") for g in rig.fake.goals[7]]
    plain = rig.client("noor").goals(7, "noor")
    assert all(g.initiatives == () for g in plain) and "cust_initiatives" not in _params(rig.requests[-1])["$select"]
    named = rig.client("noor", initiatives_property="cust_initiatives").goals(7, "noor")
    assert named and all(g.initiatives == ("Be Best in Class Operators", "Invest in our People and Culture") for g in named)
    assert _params(rig.requests[-1])["$select"].endswith(",cust_initiatives")


def test_plan_years_come_from_settings_not_from_due_dates():
    default = SuccessFactorsAccess(load_sf({}), current_year=2027).career_runway("noor")
    assert {g.plan_id for g in default.current_goals_for("noor")} == {7}  # mock: the due year, as before
    # Say plan 6 is the 2027 plan (a real plan can be due after its year ends): it is current and
    # labelled 2027, and plans the setting doesn't name are not read.
    mapped = SuccessFactorsAccess(replace(load_sf({}), plan_years={6: 2027, 5: 2026}), current_year=2027).career_runway("noor")
    current = mapped.current_goals_for("noor")
    assert current and {(g.plan_id, g.plan_year) for g in current} == {(6, 2027)}
    assert {(g.plan_id, g.plan_year) for g in mapped.goals_for("noor")} <= {(6, 2027), (5, 2026)}


def test_the_goal_budget_is_counted_across_processes(tmp_path):
    url = f"sqlite:///{tmp_path}/shared.db"
    now = [1_000_000.0]
    # Two engines on one database file: two processes, as far as the budget can tell.
    a, b = (GoalBudget(3, clock=lambda: now[0], shared=partial(take_goal_call, migrated_engine(url))) for _ in range(2))
    a.take()
    b.take()
    a.take()
    with pytest.raises(RateLimited) as e:
        b.take()
    assert e.value.code == "local-goal-budget" and 0 < e.value.retry_after <= 60
    now[0] += 61
    b.take()  # the minute has passed


def test_the_live_web_process_shares_its_goal_budget_through_the_database(tmp_path):
    engine = migrated_engine(f"sqlite:///{tmp_path}/t.db")
    acc = SuccessFactorsAccess(replace(load_sf({}), goal_budget_per_min=2), current_year=2027, engine=engine)
    assert acc.budget is not None and acc.budget.shared is not None
    assert SuccessFactorsAccess(load_sf({}), current_year=2027, engine=engine).budget is None  # mock: no budget
