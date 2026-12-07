"""`npm run sf:poc`: its config, the browser login helper, every step, and that it prints outcomes only.

All against the fake IAS and fake SuccessFactors (app/sfpoc/fakes.py). The loopback listener is real
(127.0.0.1 only); nothing leaves the machine."""

from __future__ import annotations

import socket
import threading
import urllib.request
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from conftest import LOOPBACK_PORTS

from app.connectors.errors import ConnectorConfigError, ConnectorError
from app.connectors.successfactors.ias_exchange import IasClient, jwt_claims, load_private_key
from app.sfpoc import __main__ as cli
from app.sfpoc import fakes, login
from app.sfpoc.config import load
from app.sfpoc.run import FAIL, OK, SKIPPED, WARN, run


@pytest.fixture(autouse=True)
def _in_tmp(tmp_path, monkeypatch):
    """The CLI writes its evidence folder relative to the working directory: never into the repo."""
    monkeypatch.chdir(tmp_path)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def port() -> int:
    p = free_port()
    LOOPBACK_PORTS.add(p)
    return p


@pytest.fixture
def rig(tmp_path, port):
    world = fakes.make_world(redirect_port=port)
    cfg = load(fakes.write_config(world, tmp_path, port))
    return world, cfg


def browser(world):
    def deliver(url: str) -> None:
        threading.Thread(target=lambda: urllib.request.urlopen(url, timeout=10).read(), daemon=True).start()

    return world.browser(deliver)


def go(world, cfg, **kw):
    return run(cfg, ias_http=world.ias_http, sf_http=world.sf_http, open_browser=browser(world), announce=lambda s: None, **kw)


def by_name(steps):
    return {s.name: s for s in steps}


# -- config ---------------------------------------------------------------------------------------

def test_the_example_config_loads_only_once_filled_in():
    example = Path(__file__).resolve().parents[2] / "sf-poc.example.toml"
    with pytest.raises(ConnectorConfigError):
        load(example)  # placeholders are empty on purpose: it never runs as shipped
    assert "client_secret" not in example.read_text()


def test_config_names_the_setting_never_the_value(tmp_path):
    good = {
        "token_flow": "ias",
        "ias_url": "https://t.accounts.example",
        "client_id": "CANARYclient",
        "private_key_path": "k.pem",
        "dependency_name": "SF",
        "sf_api_host": "apiXX.example.com",
        "company_id": "CO",
        "user_id": "u1",
        "test_goal_plan_id": 7,
    }

    def write(**over) -> Path:
        d = {k: v for k, v in {**good, **over}.items() if v is not None}
        p = tmp_path / "c.toml"
        p.write_text("\n".join(f"{k} = {v!r}".replace("'", '"') for k, v in d.items()), encoding="utf-8")
        return p

    cfg = load(write())
    assert cfg.sf_base_url == "https://apiXX.example.com" and cfg.private_key_path == tmp_path / "k.pem"
    assert "CANARYclient" not in repr(cfg) and "k.pem" not in repr(cfg)
    cases = {
        "ias_url": ("http://t.example", "https://"),
        "dependency_name": ("has space", "dependency_name"),
        "sf_api_host": ("evil.com/path?x", "sf_api_host"),
        "client_id": (None, "missing: client_id"),
        "token_flow": (None, "token_flow is required and has no default"),
        "test_goal_plan_id": ("seven", "test_goal_plan_id"),
    }
    for name, (value, needle) in cases.items():
        with pytest.raises(ConnectorConfigError, match=needle) as e:
            load(write(**{name: value}))
        assert "CANARYclient" not in str(e.value)
    p = write()
    p.write_text(p.read_text() + '\nclient_secret = "x"\n')
    with pytest.raises(ConnectorConfigError, match="unknown settings: client_secret"):  # no client secret setting exists
        load(p)
    with pytest.raises(ConnectorConfigError, match="can't be read"):
        load(tmp_path / "nope.toml")


# -- the browser login ----------------------------------------------------------------------------

def test_pkce_pair_is_s256_and_fresh():
    v1, c1 = login.pkce_pair()
    v2, _ = login.pkce_pair()
    import base64, hashlib

    assert c1 == base64.urlsafe_b64encode(hashlib.sha256(v1.encode()).digest()).rstrip(b"=").decode() and v1 != v2 and 43 <= len(v1) <= 128


def test_the_login_catches_the_redirect_and_redeems_the_code_with_pkce(rig, port, capsys):
    world, cfg = rig
    seen = {}

    def opener(url: str) -> bool:
        q = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
        seen.update(q)
        threading.Thread(target=lambda: urllib.request.urlopen(world.ias.complete_login(url, fakes.SUBJECT), timeout=10).read(), daemon=True).start()
        return True

    ias = IasClient(cfg.ias_url, cfg.client_id, load_private_key(cfg.private_key_path), cfg.dependency_name)
    id_token = login.sign_in(world.ias_http, ias_url=cfg.ias_url, client_id=cfg.client_id, port=port, scope="openid", open_browser=opener, confidential=ias)
    assert (seen["response_type"], seen["code_challenge_method"], seen["redirect_uri"]) == ("code", "S256", f"http://localhost:{port}/callback")
    assert jwt_claims(id_token)["sub"] == fakes.SUBJECT
    token_post = [r for r in world.ias.requests if r.method == "POST"][0]
    assert b"code_verifier=" in token_post.content and b"client_assertion=" in token_post.content and b"client_secret" not in token_post.content
    out = capsys.readouterr()
    assert id_token not in out.out + out.err and seen["state"] not in out.out + out.err and seen["code_challenge"] not in out.out + out.err


def test_a_separate_public_test_application_logs_in_with_pkce_alone_but_its_token_is_refused_at_the_exchange(rig, port, tmp_path):
    """SAP: for a same-tenant id_token the assertion's aud must be the *requesting* client's id. So a login
    through another application works (PKCE, no assertion) and the exchange then refuses it (the fake
    follows that reading; to confirm against a real IAS)."""
    world, cfg = rig
    cfg_path = cfg.private_key_path.parent / "sf-poc.toml"
    cfg_path.write_text(cfg_path.read_text().replace("[login]", f'[login]\nclient_id = "{fakes.LOGIN_CLIENT_ID}"'))
    steps = by_name(go(world, load(cfg_path)))
    assert steps["user IAS token"].status == OK and steps["token exchange"].status == FAIL and "invalid_grant" in steps["token exchange"].detail
    code_post = [r for r in world.ias.requests if r.method == "POST" and b"grant_type=authorization_code" in r.content][0]
    assert b"client_assertion" not in code_post.content and f"client_id={fakes.LOGIN_CLIENT_ID}".encode() in code_post.content


def test_a_redirect_with_the_wrong_state_is_refused_and_the_code_is_not_used(rig, port):
    world, cfg = rig

    def opener(url: str) -> bool:
        bad = world.ias.complete_login(url, fakes.SUBJECT).replace("state=", "state=x")
        threading.Thread(target=lambda: _get_ignoring_400(bad), daemon=True).start()
        return True

    with pytest.raises(ConnectorError) as e:
        login.sign_in(world.ias_http, ias_url=cfg.ias_url, client_id=cfg.client_id, port=port, scope="openid", open_browser=opener, timeout_s=5)
    assert e.value.code == "login-bad-callback"
    assert not [r for r in world.ias.requests if r.method == "POST"]  # we never redeemed it


def _get_ignoring_400(url: str) -> None:
    try:
        urllib.request.urlopen(url, timeout=10).read()
    except urllib.error.HTTPError:
        pass


def test_the_login_times_out_when_nobody_signs_in_and_reports_a_busy_port(rig, port):
    world, cfg = rig
    with pytest.raises(ConnectorError) as e:
        login.sign_in(world.ias_http, ias_url=cfg.ias_url, client_id=cfg.client_id, port=port, scope="openid", open_browser=lambda url: True, timeout_s=0.2)
    assert e.value.code == "login-timeout"
    with socket.socket() as busy:
        busy.bind(("127.0.0.1", port))
        busy.listen()
        with pytest.raises(ConnectorError) as e2:
            login.catch_code(port, "s", lambda: None, 0.1)
    assert e2.value.code == "login-port-busy"


def test_an_idp_error_on_the_redirect_is_reported_by_its_code(rig, port):
    world, cfg = rig

    def opener(url: str) -> bool:
        state = parse_qs(urlsplit(url).query)["state"][0]
        threading.Thread(target=lambda: _get_ignoring_400(f"http://localhost:{port}/callback?error=access_denied&state={state}"), daemon=True).start()
        return True

    with pytest.raises(ConnectorError) as e:
        login.sign_in(world.ias_http, ias_url=cfg.ias_url, client_id=cfg.client_id, port=port, scope="openid", open_browser=opener, timeout_s=5)
    assert e.value.code == "login-access_denied"


# -- the run ---------------------------------------------------------------------------------------

def test_the_whole_run_passes_against_the_fakes_and_cleans_up_after_itself(rig):
    world, cfg = rig
    before = len(world.sf.goals[fakes.PLAN_ID])
    steps = by_name(go(world, cfg))
    assert {n: s.status for n, s in steps.items()} == {
        "private key": OK, "user IAS token": OK, "token exchange": OK, "token lifetime": OK, "read own goals": OK,
        "create test goal": OK, "recorded modifier": OK, "delete test goal": OK, "restricted field": OK,
    }
    assert "expires_in 3600 s; JWT exp-iat 3600 s" in steps["token lifetime"].detail
    assert "modifier = 'noor'" in steps["recorded modifier"].detail and "the signed-in user" in steps["recorded modifier"].detail
    assert "refused (403)" in steps["restricted field"].detail
    assert len(world.sf.goals[fakes.PLAN_ID]) == before  # the test goal is gone
    # SuccessFactors was only ever called with the exchanged token, never the person's IAS id_token.
    bearer = {r.headers["authorization"].removeprefix("Bearer ") for r in world.sf.requests}
    assert bearer <= set(world.ias.issued) and len(bearer) == 1


def test_no_write_reads_only(rig):
    world, cfg = rig
    before = [dict(g) for g in world.sf.goals[fakes.PLAN_ID]]
    steps = by_name(go(world, cfg, no_write=True))
    assert [steps[n].status for n in ("create test goal", "recorded modifier", "delete test goal")] == [SKIPPED] * 3
    assert steps["read own goals"].status == OK and world.sf.goals[fakes.PLAN_ID] == before


def test_a_token_file_replaces_the_browser(rig, tmp_path):
    world, cfg = rig
    f = tmp_path / "t.jwt"
    f.write_text(world.ias.id_token_for(fakes.SUBJECT, fakes.CLIENT_ID) + "\n")
    steps = run(cfg, ias_http=world.ias_http, sf_http=world.sf_http, user_token_file=str(f), open_browser=lambda u: pytest.fail("no browser"), announce=lambda s: None)
    assert all(s.status == OK for s in steps) and "read from the file" in steps[1].detail
    f.write_text("not-a-jwt")
    bad = run(cfg, ias_http=world.ias_http, sf_http=world.sf_http, user_token_file=str(f), announce=lambda s: None)
    assert bad[-1].status == FAIL and bad[-1].detail == "that isn't a JWT"
    assert run(cfg, ias_http=world.ias_http, sf_http=world.sf_http, user_token_file=str(tmp_path / "missing"), announce=lambda s: None)[-1].status == FAIL


def test_an_opaque_token_stops_the_run_with_the_cause(tmp_path, port):
    world = fakes.make_world(opaque_access_tokens=True, redirect_port=port)
    cfg = load(fakes.write_config(world, tmp_path, port))
    steps = go(world, cfg)
    assert steps[-1].name == "token exchange" and steps[-1].status == FAIL and "not-jwt" in steps[-1].detail
    assert world.sf.requests == []  # nothing reached SuccessFactors


def test_a_refused_exchange_is_reported_by_its_oauth_code(rig):
    world, cfg = rig
    world.ias.inject("/oauth2/token", httpx.Response(400, json={"error": "invalid_grant", "error_description": "CANARYtext"}))
    steps = go(world, cfg)  # the first token POST is the browser login's code redemption
    assert steps[-1].name == "user IAS token" and steps[-1].status == FAIL and "login-code-refused" in steps[-1].detail
    token = world.ias.id_token_for(fakes.SUBJECT, fakes.CLIENT_ID)
    world.ias.inject("/oauth2/token", httpx.Response(401, json={"error": "invalid_client", "error_description": "CANARYtext"}))
    out = run(cfg, ias_http=world.ias_http, sf_http=world.sf_http, user_token_file=_file(cfg, token), announce=lambda s: None)
    assert out[-1].name == "token exchange" and out[-1].detail == "invalid_client, HTTP 401" and "CANARY" not in out[-1].detail


def _file(cfg, token: str) -> str:
    p = cfg.private_key_path.parent / "tok.jwt"
    p.write_text(token)
    return str(p)


def test_a_failed_delete_says_loudly_what_was_left_behind(rig):
    world, cfg = rig
    world.sf.inject("DELETE", "/odata/v2/Goal_", httpx.Response(403, json={"error": {"code": "COE_NOT_AUTHORIZED", "message": {"value": "[COE0001]CANARYtext"}}}))
    steps = by_name(go(world, cfg))
    d = steps["delete test goal"]
    assert d.status == FAIL and d.detail.startswith("LEFT BEHIND: goal ") and "COE0001" in d.detail and "CANARY" not in d.detail
    assert f"plan {fakes.PLAN_ID}" in d.detail


def test_a_refused_write_is_a_failure_and_the_run_goes_on_to_the_probe(rig):
    world, cfg = rig
    world.sf.inject("POST", "/odata/v2/Goal_", httpx.Response(403, json={"error": {"code": "COE_NOT_AUTHORIZED", "message": {"value": "[COE0001]x"}}}))
    steps = by_name(go(world, cfg))
    assert steps["create test goal"].status == FAIL and "COE0001" in steps["create test goal"].detail
    assert "recorded modifier" not in steps and steps["restricted field"].status == OK


def test_a_modifier_that_isnt_the_user_is_a_warning(rig):
    world, cfg = rig
    original = world.sf._create

    def as_technical(caller, plan_id, request):
        r = original(caller, plan_id, request)
        for g in world.sf.goals[plan_id]:
            if g["userId"] == caller and g["name"].startswith("[sf:poc"):
                g["modifier"] = "TECHNICAL_USER"
        return r

    world.sf._create = as_technical
    steps = by_name(go(world, cfg))
    assert steps["recorded modifier"].status == WARN and "NOT the signed-in user" in steps["recorded modifier"].detail


def test_the_probe_reports_empty_403_visible_and_unset(rig, tmp_path):
    world, cfg = rig
    from dataclasses import replace
    from app.sfpoc.config import ProbeConfig

    def probe(field: str | None, **kw):
        c = replace(cfg, probe=ProbeConfig(f"/odata/v2/User('{{user_id}}')", field) if field else None)
        return by_name(go(world, c, no_write=True))["restricted field"]

    assert probe("salary").status == OK and "refused (403)" in probe("salary").detail
    assert probe("compensationBand").status == OK and "came back empty" in probe("compensationBand").detail
    # A field that does come back with a value is the failure, and its value is not shown.
    world.sf.users["noor"]["leakyField"] = "CANARYsecretvalue"
    leaked = probe("leakyField")
    assert leaked.status == FAIL and "CANARYsecretvalue" not in leaked.detail and "CAME BACK" in leaked.detail
    assert probe(None).status == SKIPPED


def test_a_goal_in_the_read_path_never_prints_its_text(rig, capsys):
    world, cfg = rig
    world.sf.goals[fakes.PLAN_ID][0]["name"] = "CANARYgoaltext"
    steps = go(world, cfg)
    assert "CANARYgoaltext" not in "".join(s.detail for s in steps)


# -- the CLI ----------------------------------------------------------------------------------------

def test_the_cli_runs_end_to_end_with_fake_and_prints_no_secret(monkeypatch, capsys, port):
    worlds: list[fakes.FakeWorld] = []
    real_make, real_write = fakes.make_world, fakes.write_config

    def make(**kw):
        worlds.append(real_make(redirect_port=port, **kw))
        return worlds[-1]

    monkeypatch.setattr(fakes, "make_world", make)
    monkeypatch.setattr(fakes, "write_config", lambda w, f, p=port: real_write(w, f, port))
    assert cli.main(["--fake", "--flow", "ias"]) == 0
    out = capsys.readouterr()
    text = out.out + out.err
    assert "Result: 9 ok, 0 warn, 0 failed, 0 skipped" in text and "[FAKE: in-process, no network]" in text
    (world,) = worlds
    form_values = []
    for r in world.ias.requests:
        if r.method == "POST":
            from urllib.parse import parse_qs

            form_values += [v for vs in parse_qs(r.content.decode()).values() for v in vs if len(v) > 40]
    form_values += list(world.ias.issued) + [world.pem().decode().splitlines()[1]]
    assert len(form_values) >= 4  # the user's token, client assertions, the exchanged token and a key line were really in play
    for secret in form_values:
        assert secret not in text


def test_the_cli_exits_2_on_a_bad_config(tmp_path, capsys):
    assert cli.main(["--config", str(tmp_path / "missing.toml")]) == 2
    assert "sf-poc.example.toml" in capsys.readouterr().err


def test_the_cli_exits_1_when_a_step_fails_and_stops_before_any_call(tmp_path, port, capsys):
    world = fakes.make_world(redirect_port=port)
    cfg_path = fakes.write_config(world, tmp_path, port)
    assert cli.main(["--config", str(cfg_path), "--user-token-file", str(tmp_path / "none")]) == 1  # the missing file stops it
    assert "[FAIL] user IAS token" in capsys.readouterr().out


# -- the subject check and --expect-refused ---------------------------------------------------------------

def test_a_token_file_for_one_person_with_a_different_as_is_refused_before_any_exchange(rig, tmp_path):
    from dataclasses import replace

    world, cfg = rig
    f = tmp_path / "t.jwt"
    f.write_text(world.ias.id_token_for(fakes.SUBJECT, fakes.CLIENT_ID))  # noor's token
    steps = run(replace(cfg, user_id="ken"), ias_http=world.ias_http, sf_http=world.sf_http, user_token_file=str(f), announce=lambda s: None)  # --as ken
    assert steps[-1].name == "token subject" and steps[-1].status == FAIL and "subject_mismatch" in steps[-1].detail
    assert not [r for r in world.ias.requests if r.method == "POST"] and world.sf.requests == []  # nothing exchanged, nothing read
    ok = run(cfg, ias_http=world.ias_http, sf_http=world.sf_http, user_token_file=str(f), announce=lambda s: None)  # the control: the right user
    assert all(s.status == OK for s in ok)


def test_an_exchanged_token_for_someone_else_is_refused_and_not_used(rig):
    world, cfg = rig
    world.ias.access_user_override = "ken"
    steps = go(world, cfg)
    assert steps[-1].name == "token exchange" and steps[-1].status == FAIL and "subject_mismatch" in steps[-1].detail
    assert world.sf.requests == []


def test_the_cli_as_flag_overrides_user_id_and_the_run_fails(monkeypatch, capsys, port):
    real_make, real_write = fakes.make_world, fakes.write_config
    monkeypatch.setattr(fakes, "make_world", lambda **kw: real_make(redirect_port=port, **kw))
    monkeypatch.setattr(fakes, "write_config", lambda w, f, p=port: real_write(w, f, port))
    assert cli.main(["--fake", "--flow", "ias", "--as", "ken"]) == 1
    out = capsys.readouterr().out
    assert "test user       ken" in out and "[FAIL] token subject" in out and "subject_mismatch" in out


def test_expect_refused_signs_in_a_non_pilot_user_and_prints_the_code(rig):
    world, cfg = rig
    steps = by_name(go(world, cfg, no_write=True, expect_refused=True))
    refused = steps["non-pilot refused"]
    assert refused.status == OK and "'invalid_grant' (HTTP 400)" in refused.detail and "Match on this code" in refused.detail
    assert steps["restricted field"].name != refused.name  # a separate step from the field probe
    assert list(steps).index("non-pilot refused") > list(steps).index("restricted field")


def test_expect_refused_fails_when_the_non_pilot_user_gets_a_token(rig):
    world, cfg = rig
    world.ias.non_pilot.clear()  # the app isn't restricted to the pilot group
    world.ias.users[fakes.NON_PILOT_SUBJECT] = "someone"
    steps = by_name(go(world, cfg, no_write=True, expect_refused=True))
    assert steps["non-pilot refused"].status == FAIL and "ISSUED a token" in steps["non-pilot refused"].detail


def test_expect_refused_through_the_cli_with_the_fake_says_the_code_is_the_fakes(monkeypatch, capsys, port):
    real_make, real_write = fakes.make_world, fakes.write_config
    monkeypatch.setattr(fakes, "make_world", lambda **kw: real_make(redirect_port=port, **kw))
    monkeypatch.setattr(fakes, "write_config", lambda w, f, p=port: real_write(w, f, port))
    assert cli.main(["--fake", "--flow", "ias", "--expect-refused"]) == 0
    out = capsys.readouterr().out
    assert "Result: 10 ok" in out and "the refusal code above is the FAKE IAS's choice" in out
