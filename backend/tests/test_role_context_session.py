"""Session start for the role context (plan Part 2): the SuccessFactors reads as the person, the
allow-listed goals, the match to a role description, the stable prefix block, and the fallbacks.
Offline: the SuccessFactors fake and a mocked model."""

from __future__ import annotations

import json
import logging
from dataclasses import replace

import httpx
import pytest
from fastapi.testclient import TestClient

from app.api.schemas import RESPONSE_MODELS
from app.connectors.config import load_sf
from app.connectors.http import make_client
from app.connectors.successfactors import adapt
from app.connectors.successfactors.adapt import SfCareerRunway, existing_goals
from app.connectors.successfactors.client import SuccessFactorsClient
from app.connectors.successfactors.provider import SfSession
from app.connectors.successfactors.token import SamlBearerProvider
from app.coach.personas import get_persona
from app.coach.reference import PLAN_YEAR
from app.coach.role_context import load_session_context
from app.rolecontext.jd_fixtures import INJECTION
from app.rolecontext.model import ExistingGoal, RoleContextRecord
from app.rolecontext.titles import normalise_title

from conftest import H, persona
from test_connectors_config import SF_LIVE
from test_live_coach import out, reply
from test_sf_connector import BASE, Rig
from test_telemetry import Model, live_app, new_session, post

TWO_KEYS = {"name", "description"}


# -- helpers shared with the other role-context test files ---------------------------------------


def blocks(body: str) -> tuple[str, str]:
    """The two text blocks of the user message: the stable <session_context> and the per-turn <turn_input>."""
    content = json.loads(body)["messages"][0]["content"]
    assert [b["type"] for b in content] == ["text", "text"]
    return content[0]["text"], content[1]["text"]


def session_of(body: str) -> dict:
    first, _ = blocks(body)
    assert first.startswith("<session_context>\n") and first.endswith("\n</session_context>")
    return json.loads(first.removeprefix("<session_context>\n").removesuffix("\n</session_context>"))


def fake_of(app):
    return app.state.connectors.sf.fake


def set_title(app, user: str, title: str) -> None:
    fake_of(app).users[user]["title"] = title


def start_turn(c, model: Model, pid: str = "noor") -> str:
    """One live session, one start turn (the model replies with a plain question)."""
    model.replies.append(reply(out()))
    sid = new_session(c, pid)
    assert post(c, sid, {"type": "start"}, pid).status_code == 200
    return sid


@pytest.fixture
def live(tmp_path, monkeypatch):
    model = Model()
    app = live_app(tmp_path, monkeypatch, model, exporter="none")
    with TestClient(app) as c:
        yield c, model


# -- SuccessFactors reads -------------------------------------------------------------------------


def test_the_role_read_has_its_own_select_and_reads_the_person_as_themselves():
    rig = Rig()
    user = rig.client("noor", career_step_property="careerStep").role_user("noor")
    assert (user.title, user.department, user.job_code, user.career_step) == ("Data Engineer", "Ingestion & streaming", "J1045", "P2")
    sent = [r for r in rig.requests if r.url.path == "/odata/v2/User('noor')"][-1]
    assert sent.url.params["$select"] == "userId,title,department,jobCode,careerStep" and "$expand" not in sent.url.params


def test_career_step_is_not_requested_when_its_property_is_none_and_the_job_code_property_is_configurable():
    rig = Rig()
    rig.fake.users["noor"]["costCentreJob"] = "ZZ-9"
    user = rig.client("noor", job_code_property="costCentreJob").role_user("noor")
    assert (user.job_code, user.career_step) == ("ZZ-9", None)
    sent = [r for r in rig.requests if r.url.path == "/odata/v2/User('noor')"][-1]
    assert sent.url.params["$select"] == "userId,title,department,costCentreJob" and "careerStep" not in sent.url.query.decode()


def test_the_new_user_settings_default_to_jobcode_and_no_career_step_and_are_validated():
    cfg = load_sf(SF_LIVE)
    assert (cfg.user_job_code_property, cfg.user_career_step_property) == ("jobCode", None)
    cfg = load_sf(SF_LIVE | {"SF_USER_JOB_CODE_PROPERTY": "cust_jobCode", "SF_USER_CAREER_STEP_PROPERTY": "cust_step"})
    assert (cfg.user_job_code_property, cfg.user_career_step_property) == ("cust_jobCode", "cust_step")
    assert load_sf(SF_LIVE | {"SF_USER_CAREER_STEP_PROPERTY": "None"}).user_career_step_property is None
    with pytest.raises(Exception, match="SF_USER_JOB_CODE_PROPERTY"):
        load_sf(SF_LIVE | {"SF_USER_JOB_CODE_PROPERTY": "a,b"})
    assert load_sf({}).user_career_step_property == "careerStep"  # mock: the fixture users carry it


def test_a_payload_with_ratings_comments_and_status_yields_goals_with_exactly_two_fields():
    rig = Rig()
    extras = {"rating": 5, "comment": "Great", "achievement": 90, "state": "Completed", "stateLabel": "Completed", "percentComplete": 100, "modifier": "m"}
    plan = {"id": 6, "name": "2026 Delivering Outcomes", "startDate": "/Date(1756684800000)/", "dueDate": "/Date(1798675200000)/", "defaultTemplate": False}
    goals = [{"id": str(i), "userId": "noor", "type": "user", "flag": 0, "name": "G" * 300, "metric": "M" * 500 if i == 1 else None, "category": "Skills Development", "start": None, "due": None, "lastModified": None, **extras} for i in range(1, 13)]

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/odata/v2/GoalPlanTemplate":
            return httpx.Response(200, json={"d": {"results": [plan]}})
        if request.url.path == "/odata/v2/Goal_6":
            return httpx.Response(200, json={"d": {"results": goals}})
        return rig.fake(request)

    http = make_client(httpx.MockTransport(handler), BASE, 5)
    tokens = SamlBearerProvider(http, company_id="CO", client_id="key", issuer="goal-coach", audience="www.successfactors.com", token_url=f"{BASE}/oauth/token", key=rig.key, mode="mock")
    client = SuccessFactorsClient(http, tokens.for_session(SfSession.stub("noor")))
    runway = SfCareerRunway(client, caller="noor", live=False, current_year=2026, plan_years={6: 2026}, goal_fields=("name", "metric"))
    got = runway.session_goals_for("noor")
    assert len(got) == adapt.MAX_EXISTING_GOALS == 10
    assert all(isinstance(g, ExistingGoal) and set(vars(g)) == TWO_KEYS for g in got)
    assert len(got[0].name) == 200 and len(got[0].description) == 400 and got[1].description is None
    assert not any(v in json.dumps([vars(g) for g in got]) for v in ("Great", "Completed", "rating", "achievement"))


def test_only_current_plan_year_goals_reach_the_session():
    rig = Rig()
    runway = SfCareerRunway(rig.client("noor"), caller="noor", live=False, current_year=PLAN_YEAR)
    names = {g.name for g in runway.session_goals_for("noor")}
    assert names == {" ".join(g.description.split())[:200].strip() for g in runway.current_goals_for("noor")}
    older = {g.description[:200] for g in runway.goals_for("noor") if g.plan_year != PLAN_YEAR}
    assert older and not older & names


def test_existing_goals_drop_blank_names_and_collapse_whitespace():
    from app.connectors.successfactors.adapt import FiledGoal

    base = dict(ref="G1-1", person_ref="noor", plan_year=2026, plan_name="p", category=None, start_date="", due_date="", status="Completed", initiatives=(), last_modified="", plan_id=1, sf_id=1, plan_start="", plan_due="")
    goals = [FiledGoal(description="  ", measure="x", **base), FiledGoal(description="Keep\n  pipelines  healthy", measure="", **base)]
    assert existing_goals(goals) == (ExistingGoal("Keep pipelines healthy", None),)


# -- the loader -----------------------------------------------------------------------------------


def load(c, pid: str):
    s = c.app.state
    return load_session_context(persona(pid), s.connectors.sf, s.role_contexts, s.role_aliases)


def test_a_matched_title_loads_role_context_goals_and_card_fields(client):
    ctx = load(client, "noor")
    assert (ctx.sf_title, ctx.department, ctx.job_code, ctx.career_step) == ("Data Engineer", "Ingestion & streaming", "J1045", "P2")
    assert (ctx.match_outcome, ctx.match_via, ctx.unmatched_reason) == ("matched", "exact", None)
    assert ctx.role_context.job_title == "Data Engineer" and ctx.role_context.source_title == "Data Engineer" and ctx.jd_title == "Data Engineer"
    assert ctx.role_context.responsibilities and ctx.role_context.skills and ctx.role_context.summary
    assert ctx.jd_date == ctx.role_context.source_version == "2026-11-18"
    assert ctx.existing_goals and all(set(vars(g)) == TWO_KEYS for g in ctx.existing_goals)


def test_the_title_comes_from_the_mock_successfactors_fixture_not_personas_yaml(client):
    set_title(client.app, "noor", "Senior Data Engineer")  # not a role description in the demo set
    ctx = load(client, "noor")
    assert ctx.sf_title == "Senior Data Engineer" and persona("noor").role_title == "Data Engineer"
    assert ctx.role_context is None and ctx.unmatched_reason == "no_match"


def test_an_alias_matches_cargo_account_manager_to_the_sales_description(client):
    ctx = load(client, "tamsin")
    assert (ctx.sf_title, ctx.match_outcome, ctx.match_via) == ("Cargo Account Manager", "matched", "alias")
    assert ctx.jd_title == "Sales Account Manager" and ctx.role_context.job_title == "Cargo Account Manager"


@pytest.mark.parametrize(
    ("title", "reason"),
    [("Program Manager", "ambiguous"), ("Operations Notes", "unusable"), ("Reward Analyst", "unusable"), ("Pricing Analyst", "unusable"), ("Broken File", "unusable"), ("Nobody Knows", "no_match")],
)
def test_ambiguous_unusable_and_missing_descriptions_are_unmatched(client, title, reason):
    set_title(client.app, "noor", title)
    ctx = load(client, "noor")
    assert ctx.match_outcome == "unmatched" and ctx.role_context is None and ctx.unmatched_reason == reason
    assert ctx.jd_title is None and ctx.jd_date is None


def test_a_failed_successfactors_read_degrades_and_logs_a_category_only(client, caplog, monkeypatch):
    monkeypatch.setitem(SuccessFactorsClient.__init__.__kwdefaults__, "sleeper", lambda s: None)  # no real backoff
    set_title(client.app, "noor", "Data Engineer CANARYtitle")
    fake_of(client.app).inject("GET", "/odata/v2/User", httpx.Response(503, json={}), times=3)
    caplog.set_level(logging.DEBUG)
    ctx = load(client, "noor")
    assert (ctx.sf_title, ctx.role_context, ctx.existing_goals, ctx.match_outcome, ctx.unmatched_reason) == (None, None, (), "unmatched", "no_title")
    lines = [r.getMessage() for r in caplog.records if r.name == "goal_coach.role_context"]
    assert lines and all("category=" in m for m in lines) and not any("CANARY" in m or "Data Engineer" in m for m in lines)


def test_a_failed_goal_read_keeps_the_role_context(client):
    fake_of(client.app).inject("GET", "/odata/v2/Goal_", httpx.Response(500, json={}), times=9)
    ctx = load(client, "noor")
    assert ctx.role_context is not None and ctx.existing_goals == ()


def test_a_store_failure_is_no_role_description_not_a_failed_start(client):
    class Broken:
        def get(self, key):
            raise RuntimeError("database says CANARYdb")

    s = client.app.state
    ctx = load_session_context(persona("noor"), s.connectors.sf, Broken(), s.role_aliases)
    assert ctx.sf_title == "Data Engineer" and ctx.role_context is None and ctx.match_outcome == "unmatched"


# -- the session and the API ----------------------------------------------------------------------


def test_the_session_start_survives_a_successfactors_failure(live, caplog, monkeypatch):
    c, model = live
    monkeypatch.setitem(SuccessFactorsClient.__init__.__kwdefaults__, "sleeper", lambda s: None)
    fake_of(c.app).inject("GET", "/odata/v2/User", httpx.Response(503, json={}), times=3)
    caplog.set_level(logging.DEBUG)
    r = c.post("/api/coach/sessions", headers=H("noor"))
    assert r.status_code == 201 and r.json()["session"]["coach"] == "live"
    assert any(r.name == "goal_coach.role_context" and "category=" in r.getMessage() for r in caplog.records)
    model.replies.append(reply(out()))
    assert post(c, r.json()["session"]["id"], {"type": "start"}).status_code == 200
    turn = json.loads(model.bodies[-1])["messages"][0]["content"]
    assert session_of(model.bodies[-1]) == {"role_context": None, "existing_goals": []}
    assert turn[1]["text"].startswith("<turn_input>")


def test_the_session_carries_the_context_captured_once_and_a_restart_keeps_it(live):
    c, model = live
    sid = start_turn(c, model)
    first = session_of(model.bodies[-1])
    assert first["role_context"]["job_title"] == "Data Engineer" and first["existing_goals"]
    # SuccessFactors changes mid-session: the session still sends what it captured at the start.
    set_title(c.app, "noor", "Nobody Knows")
    model.replies += [reply(out()), reply(out(step="workDetail"))]
    assert post(c, sid, {"type": "choose", "optionId": "o1"}).status_code == 200
    assert post(c, sid, {"type": "restart"}).status_code == 200  # a restart starts the interview again, not the capture
    assert session_of(model.bodies[-2]) == first and session_of(model.bodies[-1]) == first
    assert blocks(model.bodies[-1])[0] == blocks(model.bodies[-2])[0]


def test_the_card_endpoint_says_the_title_and_which_description_matched(client):
    card = client.get("/api/role-context", headers=H("noor")).json()
    assert card == {"title": "Data Engineer", "titleSource": "successfactors", "roleDescription": {"title": "Data Engineer", "date": "2026-11-18"}, "match": "matched", "via": "exact"}
    alias = client.get("/api/role-context", headers=H("tamsin")).json()
    assert alias["roleDescription"]["title"] == "Sales Account Manager" and alias["via"] == "alias" and alias["title"] == "Cargo Account Manager"
    set_title(client.app, "imani", "Nobody Knows")
    none = client.get("/api/role-context", headers=H("imani")).json()
    assert none == {"title": "Nobody Knows", "titleSource": "successfactors", "roleDescription": None, "match": "unmatched", "via": None}
    assert client.get("/api/role-context").status_code == 401  # identity required


def test_the_card_falls_back_to_the_profile_title_when_successfactors_fails(client, monkeypatch):
    monkeypatch.setitem(SuccessFactorsClient.__init__.__kwdefaults__, "sleeper", lambda s: None)
    fake_of(client.app).inject("GET", "/odata/v2/User", httpx.Response(503, json={}), times=3)
    card = client.get("/api/role-context", headers=H("noor")).json()
    assert card["title"] == "Data Engineer" and card["titleSource"] == "profile" and card["roleDescription"] is None


def test_the_card_carries_no_text_beyond_titles_and_a_date(client):
    card = client.get("/api/role-context", headers=H("noor")).json()
    text = json.dumps(card)
    assert "Builds and runs" not in text and "J1045" not in text and "P2" not in text and "Ingestion" not in text


def test_scripted_sessions_are_unchanged_and_make_no_successfactors_call_at_start(client):
    before = len(fake_of(client.app).tokens)
    s = client.post("/api/coach/sessions", headers=H("noor")).json()["session"]
    assert "coach" not in s and set(s) == {"id", "personaId", "step", "variant", "transcript", "prompt", "proposal", "mode", "reflection"}
    assert len(fake_of(client.app).tokens) == before
    RESPONSE_MODELS["CoachSession"].model_validate(s)


# -- the stable prefix block ----------------------------------------------------------------------


def test_two_turns_of_a_session_send_a_byte_identical_cached_first_block(live):
    c, model = live
    sid = start_turn(c, model)
    model.replies.append(reply(out(step="workDetail")))
    assert post(c, sid, {"type": "choose", "optionId": "o1"}).status_code == 200
    a, b = (json.loads(x)["messages"][0]["content"] for x in model.bodies[-2:])
    assert a[0] == b[0] and a[0]["cache_control"] == {"type": "ephemeral"} and "cache_control" not in b[1]
    assert a[1] != b[1] and b[1]["text"].startswith("<turn_input>\n")
    assert a[0]["text"].startswith("<session_context>\n") and list(session_of(model.bodies[-1])) == ["role_context", "existing_goals"]


def test_a_different_role_gets_a_different_first_block(live):
    c, model = live
    start_turn(c, model, "noor")
    start_turn(c, model, "imani")
    assert blocks(model.bodies[-1])[0] != blocks(model.bodies[-2])[0]
    assert session_of(model.bodies[-1])["role_context"]["job_title"] == "HR Business Partner"


def test_the_turn_block_has_everything_but_the_session_keys(live):
    c, model = live
    start_turn(c, model)
    turn = json.loads(blocks(model.bodies[-1])[1].removeprefix("<turn_input>\n").removesuffix("\n</turn_input>"))
    assert "role_context" not in turn and "existing_goals" not in turn
    assert {"person", "plan_year", "current_step", "role_vocabulary", "career_runway", "conversation", "event"} == set(turn)


def test_unmatched_falls_back_to_the_role_family_vocabulary(live):
    c, model = live
    set_title(c.app, "noor", "Nobody Knows")
    start_turn(c, model)
    assert session_of(model.bodies[-1])["role_context"] is None
    turn = json.loads(blocks(model.bodies[-1])[1].removeprefix("<turn_input>\n").removesuffix("\n</turn_input>"))
    assert turn["role_vocabulary"]["work_types"] and turn["role_vocabulary"]["focus_areas"] and turn["person"]["role_family"] == "data-engineering"
    card = c.get("/api/role-context", headers=H("noor")).json()
    assert card["roleDescription"] is None and card["match"] == "unmatched"


# -- the session fields exist and default ---------------------------------------------------------


def test_coach_session_fields_default_to_none_and_empty():
    from app.coach.state_machine import create_session

    s = create_session(get_persona("noor"))
    assert s.role_context is None and s.existing_goals == ()
    assert replace(s, existing_goals=(ExistingGoal("x", None),)).existing_goals[0].name == "x"


def test_stored_record_title_keys_are_normalised_for_the_match(client):
    rec = client.app.state.role_contexts.get(normalise_title("Data Engineer"))
    assert rec is not None and INJECTION not in json.dumps(rec.sections)


# -- CON15: the role context is the person's own ---------------------------------------------------

BANNED_KEYS = {"role_context", "roleContext", "roleDescription", "existing_goals", "existingGoals", "jobCode", "job_code", "careerStep", "match", "titleSource"}


def _walk(value):
    if isinstance(value, dict):
        for k, v in value.items():
            yield k
            yield from _walk(v)
    elif isinstance(value, list):
        for v in value:
            yield from _walk(v)


def test_role_context_never_appears_in_team_responses_or_drafts(live):
    c, model = live
    sid = start_turn(c, model)  # the person's session holds the role context
    saved = {"description": "Calm guests", "measure": "Three say so", "category": "Skills Development", "startDate": "2027-01-01", "dueDate": "2027-12-31", "source": "coach"}
    assert c.put("/api/drafts/" + "a" * 32, headers=H("noor"), json=saved).status_code == 200
    seen = [c.get(path, headers=H("noor")).json() for path in ("/api/drafts",)]
    for path in ("/api/team", "/api/team/people/noor", "/api/team/people/arjun-batra", "/api/team/insights"):
        r = c.get(path, headers=H("ken"))
        assert r.status_code == 200, path
        seen.append(r.json())
    for body in seen:
        assert not set(_walk(body)) & BANNED_KEYS
        text = json.dumps(body)
        assert "Builds and runs the data pipelines" not in text and "J1045" not in text and "Strong SQL and Python" not in text
    assert sid


def test_the_goal_description_field_is_name_only_by_default_and_fails_closed():
    from app.connectors.config import ConnectorConfigError

    assert load_sf({}).existing_goals_fields == ("name",) and load_sf(SF_LIVE).existing_goals_fields == ("name",)
    assert load_sf({"EXISTING_GOALS_FIELDS": " name , Metric "}).existing_goals_fields == ("name", "metric")
    for bad in ("metric", "name,metric,comments", "all", "name,achievement"):
        with pytest.raises(ConnectorConfigError):
            load_sf({"EXISTING_GOALS_FIELDS": bad})


def test_existing_goals_carry_no_metric_text_unless_asked():
    rig = Rig()
    cur = SfCareerRunway(rig.client("noor"), caller="noor", live=False, current_year=PLAN_YEAR)
    only_name = cur.session_goals_for("noor")
    both = SfCareerRunway(rig.client("noor"), caller="noor", live=False, current_year=PLAN_YEAR, goal_fields=("name", "metric")).session_goals_for("noor")
    assert only_name and all(g.description is None for g in only_name)
    assert any(g.description for g in both) and [g.name for g in both] == [g.name for g in only_name]


# -- GET /api/role-context reads SuccessFactors as the person, through the per-user token provider only --------


def test_the_role_card_read_goes_through_the_per_user_token_provider(live, monkeypatch):
    c, _model = live
    sf = c.app.state.connectors.sf
    sessions = []
    real = sf.tokens.for_session

    def spy(session):
        sessions.append(session.user_id)
        return real(session)

    monkeypatch.setattr(sf.tokens, "for_session", spy)
    calls = []
    real_http = sf.http.request

    def http(method, url, **kw):
        calls.append((method, str(url), (kw.get("headers") or {}).get("Authorization", "")[:7]))
        return real_http(method, url, **kw)

    monkeypatch.setattr(sf.http, "request", http)
    r = c.get("/api/role-context", headers={"X-Demo-Persona": "noor"})
    assert r.status_code == 200 and r.json()["titleSource"] == "successfactors"
    assert sessions and set(sessions) == {"noor"}  # a session for the caller, never another person or a service identity
    data_calls = [x for x in calls if "/odata/v2/" in x[1]]
    assert data_calls and all(x[2] == "Bearer " for x in data_calls)  # every data read carried a token the provider minted
    assert all("/oauth/token" in x[1] or "/odata/v2/" in x[1] for x in calls)  # nothing but the token exchange and the OData reads


def test_with_successfactors_live_the_role_card_refuses_the_demo_header_and_makes_no_call(live, monkeypatch):
    from dataclasses import replace

    c, _model = live
    sf = c.app.state.connectors.sf
    monkeypatch.setattr(sf, "cfg", replace(sf.cfg, mode="live"))
    calls = []
    real_http = sf.http.request
    monkeypatch.setattr(sf.http, "request", lambda *a, **k: (calls.append(a), real_http(*a, **k))[1])
    r = c.get("/api/role-context", headers={"X-Demo-Persona": "noor"})
    assert r.status_code == 503 and calls == []  # same identity gate as every route: live reads need a real session


def test_the_session_start_reader_has_no_other_way_to_reach_successfactors():
    import ast
    import inspect

    import app.coach.role_context as rc

    tree = ast.parse(inspect.getsource(rc))
    attrs = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
    names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
    assert not attrs & {"http", "tokens", "token", "client", "fake", "key", "invalidate"}  # no raw client, token or fake
    assert not names & {"SfSession", "SamlBearerProvider", "SuccessFactorsClient", "mock_signing_key"}
    assert "career_runway" in attrs  # the per-person adapter is the only door
