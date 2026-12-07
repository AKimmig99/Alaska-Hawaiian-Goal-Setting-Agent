"""`sf:poc` preview evidence harness (A-03..A-06), against the fakes only. The fake proves our assumptions, no more.

Covers: both token flows, each command, the safety rules (shape not values, consent for writes, dry run,
cleanup even on failure, the evidence folder and purge), --assertion-token id|access, and that no token,
assertion, key, cookie or Authorization header reaches the console, the logs or the evidence files."""

from __future__ import annotations

import json
import re
import socket
import threading
import urllib.request
from dataclasses import replace
from pathlib import Path

import httpx
import pytest
from conftest import LOOPBACK_PORTS
from cryptography.hazmat.primitives import serialization

from app.connectors.errors import ConnectorConfigError
from app.connectors.successfactors.ias_exchange import jwt_claims
from app.sfpoc import __main__ as cli
from app.sfpoc import commands, evidence, fakes
from app.sfpoc.auth import SamlMinter, acquire
from app.sfpoc.common import FAIL, OK, SKIPPED, WARN
from app.sfpoc.config import load
from app.sfpoc.evidence import Evidence
from app.sfpoc.run import run


@pytest.fixture(autouse=True)
def _in_tmp(tmp_path, monkeypatch):
    """The CLI writes its evidence folder relative to the working directory: never into the repo."""
    monkeypatch.chdir(tmp_path)


CONSENT = "Lorence Alacar, 2026-12-01, Teams"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def port() -> int:
    p = free_port()
    LOOPBACK_PORTS.add(p)
    return p


class Rig:
    def __init__(self, tmp_path: Path, port: int, flow: str, **world_kw) -> None:
        self.world = fakes.make_world(flow=flow, redirect_port=port, **world_kw)
        self.cfg = replace(load(fakes.write_config(self.world, tmp_path, port)), evidence_dir=tmp_path / "evidence")
        self.steps: list[tuple[str, str, str]] = []
        self.ev = Evidence(self.cfg.evidence_dir, "test", fake=True, flow=flow, host=self.cfg.sf_api_host, user_id=self.cfg.user_id, plans=self.cfg.plans)
        self.port = port

    def add(self, name: str, status: str, detail: str) -> None:
        self.steps.append((name, status, detail))
        self.ev.step(name, status, detail)

    def browser(self):
        def deliver(url: str) -> None:
            threading.Thread(target=lambda: urllib.request.urlopen(url, timeout=10).read(), daemon=True).start()

        return self.world.browser(deliver)

    def ctx(self, **kw) -> commands.Ctx:
        access = acquire(self.cfg, ias_http=self.world.ias_http, sf_http=self.world.sf_http, add=self.add, evidence=self.ev, open_browser=self.browser() if self.world.ias else None, announce=lambda s: None, signing_key=self.world.signing_key, **kw)
        assert access is not None, self.steps
        return commands.Ctx(self.cfg, access.sf, self.ev, self.add)

    def by(self) -> dict[str, tuple[str, str]]:
        return {n: (s, d) for n, s, d in self.steps}


@pytest.fixture(params=["saml-keyvault", "ias"])
def rig(request, tmp_path, port) -> Rig:
    return Rig(tmp_path, port, request.param)


# -- 0. the token flow has no default ------------------------------------------------------------------

def test_the_sf_poc_config_requires_a_token_flow_and_each_flows_own_settings(tmp_path, port):
    world = fakes.make_world(flow="saml-keyvault", redirect_port=port)
    p = fakes.write_config(world, tmp_path, port)
    assert load(p).token_flow == "saml-keyvault"
    p.write_text(p.read_text().replace('token_flow = "saml-keyvault"\n', ""))
    with pytest.raises(ConnectorConfigError, match="token_flow is required and has no default"):
        load(p)
    p.write_text(p.read_text() + 'token_flow = "basic"\n')
    with pytest.raises(ConnectorConfigError, match="token_flow is required"):
        load(p)
    p.write_text(p.read_text().replace('token_flow = "basic"\n', 'token_flow = "saml-keyvault"\n').replace("saml_audience", "saml_aud"))
    with pytest.raises(ConnectorConfigError, match="unknown settings: saml_aud"):
        load(p)


def test_saml_keyvault_in_sf_poc_refuses_any_user_but_the_configured_test_user(tmp_path, port, capsys):
    rig = Rig(tmp_path, port, "saml-keyvault")
    minter = SamlMinter(rig.cfg, rig.world.signing_key, rig.world.sf_http)
    with pytest.raises(Exception) as e:
        minter.mint("ken")  # the Key Vault key could sign for anyone: this harness never asks it to
    assert getattr(e.value, "code", None) == "user-not-allowed"
    assert not [r for r in rig.world.sf.requests if r.url.path == "/oauth/token"]  # nothing was signed or sent
    assert minter.mint(rig.cfg.user_id)[0]
    # and through the CLI: --as another user is refused before anything happens
    assert cli.main(["--fake", "--flow", "saml-keyvault", "--as", "ken", "roundtrip"]) == 2
    assert "only for the configured test user" in capsys.readouterr().err
    assert cli.main(["--fake", "--flow", "saml-keyvault", "--as", "noor", "roundtrip", "--evidence-dir", str(tmp_path / "e")]) == 0  # the test user itself is fine


def test_both_flows_get_a_token_and_read_as_the_test_user(rig):
    ctx = rig.ctx()
    assert all(s != FAIL for _, s, _ in rig.steps)
    commands.roundtrip(ctx)
    assert rig.by()["read goals, plan 7"][0] == OK


# -- A-03 roundtrip ----------------------------------------------------------------------------------------

def test_roundtrip_records_plan_ids_counts_hashed_ids_and_the_limitations_seen(rig):
    commands.roundtrip(rig.ctx())
    j = rig.ev.to_json()
    plans = j["findings"]["Goal plan templates found (ids and names: configuration, not personal data)"]
    assert [p["id"] for p in plans] == [4, 5, 6, 7]
    (read,) = j["findings"]["Test user's goals read (counts and hashed ids)"]
    assert read["count"] == 2 and all(g.startswith("h:") for g in read["goal_ids"]) and "1001" not in json.dumps(read)
    assert j["limitations_seen"] == {"dataserviceversion": "2.0", "x-fake-ratelimit-remaining": "49"}
    assert rig.by()["goal plans found"][0] == OK


def test_roundtrip_warns_when_a_configured_plan_isnt_there(rig):
    rig.cfg = replace(rig.cfg, goal_plan_ids=(7, 99))
    commands.roundtrip(rig.ctx())
    assert rig.by()["goal plans found"][0] == WARN and "99" in rig.by()["goal plans found"][1]


# -- A-04 read-surface ---------------------------------------------------------------------------------------

def test_read_surface_reports_names_types_maxlength_and_teammemberssize(rig):
    commands.read_surface(rig.ctx())
    f = rig.ev.to_json()["findings"]
    assert f["teamMembersSize"] == {"state": "present", "type": "number", "equals_direct_report_count": True, "http_status": 200}
    assert f["Goal_<plan> properties returned (name: JSON type)"]["name"] == "string"
    lld = f["LLD-05 lengths vs the service"]
    assert [(r["LLD-05 field"], r["observed MaxLength"], r["matches LLD-05"]) for r in lld] == [("goal_description", "500", True), ("measure_of_success", "1000", True)]
    assert f["Goal names: observed vs API guide"]["in_guide_NOT_observed"] == []
    assert len(f["Reporting chain (counts and hashed ids)"]["managers_up"]) == 2 and len(f["Reporting chain (counts and hashed ids)"]["direct_reports"]) == 2
    assert all(x.startswith("h:") for x in f["Reporting chain (counts and hashed ids)"]["managers_up"])
    assert "ken" not in json.dumps(f)  # the manager's id is hashed


def test_read_surface_flags_a_divergence_from_llt05_and_a_missing_team_members_size(rig):
    rig.world.sf.max_lengths["name"] = 255
    original = rig.world.sf._user_one
    rig.world.sf._user_one = lambda uid, params: original(uid, {**params, "$select": params.get("$select", "").replace("teamMembersSize", "userId")})  # the property doesn't exist
    commands.read_surface(rig.ctx())
    by = rig.by()
    assert by["LLD-05 lengths"][0] == WARN and "goal_description: expects 500, MaxLength 255" in by["LLD-05 lengths"][1]
    assert by["teamMembersSize"][0] == WARN and by["teamMembersSize"][1].startswith("absent")


# -- A-06 sensitive -----------------------------------------------------------------------------------------------

def test_sensitive_records_present_absent_empty_403_404_and_never_a_value(rig):
    ctx = rig.ctx()
    commands.sensitive(ctx)
    rows = {r["item"]: r["result"] for r in rig.ev.to_json()["findings"]["Sensitive fields: what the named test user's role gets back (never values)"]}
    assert rows == {"compensation": "403", "past performance": "404", "race": "empty", "ethnicity": "absent"}
    rig.world.sf.leak = True  # the role CAN read the race field
    rig.steps.clear()
    rig.ev.findings.clear()
    commands.sensitive(ctx)
    leaked = [s for s in rig.steps if s[0] == "sensitive: race"][-1]
    assert leaked[1] == FAIL and "a value came back" in leaked[2] and "CANARYrace" not in json.dumps(rig.ev.to_json())


def test_sensitive_needs_a_configured_list(rig):
    rig.cfg = replace(rig.cfg, sensitive=())
    commands.sensitive(rig.ctx())
    assert rig.by()["sensitive list"][0] == FAIL


@pytest.mark.parametrize(
    ("status", "body", "expected"),
    [
        (403, {}, "403"), (404, {}, "404"), (400, {}, "other:400"), (500, {}, "other:500"),
        (400, {"error": {"code": "COE_GENERAL_BAD_REQUEST", "message": {"value": "[COE0003]Could not find property with name: f"}}}, "absent"),
        (400, {"error": {"code": "COE_GENERAL_BAD_REQUEST", "message": {"value": "[COE0003]Could not find property with name: other_field"}}}, "other:400"),  # names a different property
        (400, {"error": {"code": "COE_GENERAL_BAD_REQUEST", "message": {"value": "[COE0018]The $filter expression is invalid for f"}}}, "other:400"),  # a bad filter, not an unknown property
        (400, {"error": {"message": {"value": "unknown property foobar"}}}, "other:400"),
        (200, {"d": {"results": []}}, "empty"),
        (200, {"d": {"results": [{"a": 1}]}}, "absent"),
        (200, {"d": {"results": [{"f": ""}]}}, "empty"),
        (200, {"d": {"results": [{"f": None}]}}, "empty"),
        (200, {"d": {"f": 0}}, "present"),
        (200, {"d": {"results": [{"f": "x"}]}}, "present"),
    ],
)
def test_classify_covers_every_answer(status, body, expected):
    assert commands.classify(httpx.Response(status, json=body), "f") == expected


def test_classify_cross_checks_metadata_so_a_400_is_never_a_false_all_clear():
    named = httpx.Response(400, json={"error": {"message": {"value": "[COE0003]Could not find property with name: f"}}})
    assert commands.classify(named, "f", entity_known=True, field_in_metadata=False) == "absent"
    assert commands.classify(named, "f", entity_known=True, field_in_metadata=True) == "query-error"  # $metadata says the field exists
    assert commands.classify(httpx.Response(400, json={}), "f", entity_known=True, field_in_metadata=True) == "query-error"
    assert commands.classify(named, "f", entity_known=False) == "other:400"  # the entity isn't in $metadata: a typo'd path
    assert commands.classify(httpx.Response(404, json={}), "f", entity_known=False) == "other:404"
    assert commands.classify(httpx.Response(404, json={}), "f", entity_known=True) == "404"
    assert commands.classify(httpx.Response(404, json={}), "f") == "404"  # no $metadata to check against


def test_a_typod_entity_path_and_a_field_in_metadata_that_400s_are_never_green(rig):
    from dataclasses import replace as rep

    from app.sfpoc.config import SensitiveItem

    named = httpx.Response(400, json={"error": {"code": "COE_GENERAL_BAD_REQUEST", "message": {"value": "[COE0003]Could not find property with name: paycompvalue"}}})
    items = (
        SensitiveItem("typo, 400 naming the field", "/odata/v2/EmpPayCompRecuring?$filter=userId eq '{user_id}'", "paycompvalue"),  # a typo'd entity
        SensitiveItem("typo, plain 404", "/odata/v2/PerGlobalInfoUsa", "race1"),
        SensitiveItem("in $metadata, 400", "/odata/v2/PerGlobalInfoUSA?$filter=badfilter", "race1"),  # the field exists: our query is wrong
        SensitiveItem("really absent", "/odata/v2/PerPersonal?$filter=personIdExternal eq '{user_id}'", "ethnicity"),
        SensitiveItem("really 403", "/odata/v2/EmpPayCompRecurring?$filter=userId eq '{user_id}'", "paycompvalue"),
    )
    rig.cfg = rep(rig.cfg, sensitive=items)
    ctx = rig.ctx()
    rig.world.sf.inject("GET", "EmpPayCompRecuring", named)
    rig.world.sf.inject("GET", "PerGlobalInfoUSA", httpx.Response(400, json={"error": {"code": "COE_GENERAL_BAD_REQUEST", "message": {"value": "[COE0018]Invalid $filter"}}}))
    rig.world.sf.inject("GET", "PerPersonal", httpx.Response(400, json={"error": {"message": {"value": "[COE0003]Could not find property with name: ethnicity"}}}))
    commands.sensitive(ctx)
    by = rig.by()
    rows = {r["item"]: r["result"] for r in rig.ev.to_json()["findings"]["Sensitive fields: what the named test user's role gets back (never values)"]}
    assert rows == {"typo, 400 naming the field": "other:400", "typo, plain 404": "other:404", "in $metadata, 400": "query-error", "really absent": "absent", "really 403": "403"}
    for name in ("typo, 400 naming the field", "typo, plain 404", "in $metadata, 400"):
        assert by[f"sensitive: {name}"][0] == WARN, name  # never OK
    assert by["sensitive: really absent"][0] == OK and by["sensitive: really 403"][0] == OK
    assert "our query is wrong" in by["sensitive: in $metadata, 400"][1]


def test_without_metadata_a_400_is_absent_only_if_it_names_the_property(rig):
    rig.world.sf.inject("GET", "$metadata", httpx.Response(500))
    ctx = rig.ctx()
    rig.world.sf.inject("GET", "PerPersonal", httpx.Response(400, json={}))
    commands.sensitive(ctx)
    by = rig.by()
    assert by["$metadata"][0] == WARN and by["sensitive: ethnicity"][0] == WARN and "other:400" in by["sensitive: ethnicity"][1]


# -- A-05 write-path -------------------------------------------------------------------------------------------------

def test_write_path_round_trips_exact_lengths_byte_for_byte_and_cleans_up(rig):
    before = [dict(g) for g in rig.world.sf.goals[7]]
    commands.write_path(rig.ctx(), "abc12345", extended=False)
    f = rig.ev.to_json()["findings"]
    a, b = f["Exact-length round trips (KBA 3785922)"]
    assert a["sent"] == {"description_chars": 500, "description_bytes": 500, "measure_chars": 1000, "measure_bytes": 1000} and a["result"] == "identical"
    assert a["description_byte_for_byte"] and a["measure_byte_for_byte"] and a["modifier"] == "noor"
    assert b["sent"]["description_chars"] == 500 and b["sent"]["description_bytes"] > 500 and b["result"] == "identical"
    assert "characters" in f["Does the limit count characters or bytes?"]
    assert [p["http_status"] for p in f["Validation failures (never an auth failure)"]] == [400, 400]
    assert f["Cleanup"] == {"goals_left_behind": []} and rig.world.sf.goals[7] == before
    assert rig.by()["cleanup"][0] == OK


def test_silent_truncation_is_a_finding_and_the_limit_unit_is_read_from_it(tmp_path, port):
    # the KBA 3785922 behaviour: MaxLength counts BYTES and an over-long value is silently cut, not refused
    rig = Rig(tmp_path, port, "saml-keyvault", limit_unit="bytes", over_limit="truncate")
    commands.write_path(rig.ctx(), "abc12345", extended=False)
    a, b = rig.ev.to_json()["findings"]["Exact-length round trips (KBA 3785922)"]
    assert a["result"] == "identical"
    assert b["result"].startswith("TRUNCATED") and b["description_byte_for_byte"] is False and b["returned"]["description_bytes"] <= 500 < b["sent"]["description_bytes"]
    assert b["description_first_difference_at_byte"] is not None
    verdict = rig.ev.to_json()["findings"]["Does the limit count characters or bytes?"]
    assert verdict.startswith("bytes (silently cut") and "KBA 3785922" in verdict
    by = rig.by()
    assert by["insert B: accented at the limit"][0] == WARN and "Silent truncation" in by["insert B: accented at the limit"][1]
    assert by["validation failure (over-length)"][0] == WARN and "FINDING" in by["validation failure (over-length)"][1]  # accepted and cut, not refused
    assert by["cleanup"][0] == OK  # the goals the validation probes created are deleted too


def test_a_byte_limit_that_rejects_says_bytes(tmp_path, port):
    rig = Rig(tmp_path, port, "saml-keyvault", limit_unit="bytes", over_limit="reject")
    commands.write_path(rig.ctx(), "abc12345", extended=False)
    assert rig.ev.to_json()["findings"]["Does the limit count characters or bytes?"].startswith("bytes (the accented text")
    assert rig.by()["cleanup"][0] == OK


def test_extended_runs_merge_upsert_and_a_read_only_batch_on_the_goal_this_run_created(rig):
    commands.write_path(rig.ctx(), "abc12345", extended=True)
    ext = {r["op"]: r for r in rig.ev.to_json()["findings"]["Extended: Merge, Upsert, $batch"]}
    assert ext["MERGE"]["applied"] and ext["UPSERT"]["applied"] and ext["UPSERT"]["per_record_status"] == "OK"
    assert ext["$batch (read-only)"]["response_content_type"] == "multipart/mixed" and ext["$batch (read-only)"]["parts_answered_200"] == 1
    assert rig.by()["cleanup"][0] == OK
    batch = [r for r in rig.world.sf.requests if r.url.path == "/odata/v2/$batch"][0]
    assert b"GET Goal_7(" in batch.content and b"POST" not in batch.content and b"MERGE" not in batch.content  # no write inside the batch


def test_upsert_and_merge_refuse_a_goal_this_run_did_not_create(rig):
    wp = commands.WritePath(rig.ctx(), "abc12345")
    with pytest.raises(AssertionError, match="did not create"):
        wp.extended(1001)  # one of the test user's existing goals
    assert not [r for r in rig.world.sf.requests if r.method == "POST" and r.url.path in ("/odata/v2/upsert", "/odata/v2/Goal_7(1001L)")]


def test_every_write_is_the_test_users_own_goal_in_the_one_configured_plan(rig):
    commands.write_path(rig.ctx(), "abc12345", extended=True)
    posts = [r for r in rig.world.sf.requests if r.method == "POST" and r.url.path.startswith("/odata/v2/Goal_")]
    assert posts and {r.url.path.split("(")[0] for r in posts} == {"/odata/v2/Goal_7"}
    creates = [json.loads(r.content) for r in posts if r.url.path == "/odata/v2/Goal_7" and r.method == "POST"]
    assert len(creates) == 4 and all(b["userId"] == "noor" and "[sf:poc abc12345]" in b["name"] for b in creates)
    merges = [json.loads(r.content) for r in posts if r.url.path != "/odata/v2/Goal_7"]
    assert merges == [{"metric": merges[0]["metric"]}] and "[sf:poc abc12345]" in merges[0]["metric"]
    wp = commands.WritePath(rig.ctx(), "m")
    with pytest.raises(AssertionError):
        wp._post_goal({"userId": "ken"}, "x")  # another person's goal: never


def test_cleanup_runs_even_when_a_step_blows_up_and_asserts_nothing_is_left(tmp_path, port):
    rig = Rig(tmp_path, port, "saml-keyvault")
    # the third insert (the bad-state probe) dies on the wire; goals A and B already exist
    calls = {"n": 0}
    real = rig.world.sf_http._transport

    class Flaky(httpx.BaseTransport):
        def handle_request(self, request):
            if request.method == "POST" and request.url.path == "/odata/v2/Goal_7":
                calls["n"] += 1
                if calls["n"] == 3:
                    raise httpx.ConnectError("boom")
            return real.handle_request(request)

    ctx = rig.ctx()
    before = [g["id"] for g in rig.world.sf.goals[7]]
    rig.world.sf_http._transport = Flaky()
    with pytest.raises(httpx.ConnectError):
        commands.write_path(ctx, "abc12345", extended=False)
    assert rig.by()["cleanup"][0] == OK  # asserted in the finally, though the run raised
    assert [g["id"] for g in rig.world.sf.goals[7]] == before  # goals A and B (made before the failure) are gone


def test_a_goal_that_cant_be_deleted_is_reported_as_left_behind_with_its_id(tmp_path, port):
    rig = Rig(tmp_path, port, "saml-keyvault")
    rig.world.sf.inject("DELETE", "/odata/v2/Goal_", httpx.Response(500, json={"error": {"code": "X", "message": {"value": "[COE9]x"}}}), times=12)
    commands.write_path(rig.ctx(), "abc12345", extended=False)
    status, detail = rig.by()["cleanup"]
    assert status == FAIL and detail.startswith("LEFT BEHIND in plan 7: goal id(s) ") and "[sf:poc abc12345]" in detail
    assert rig.ev.to_json()["findings"]["Cleanup"]["goals_left_behind"]


def test_the_write_path_never_causes_an_auth_failure_on_purpose(rig):
    commands.write_path(rig.ctx(), "abc12345", extended=True)
    # one token request for the whole run: no retries, no repeated assertions
    assert len([r for r in rig.world.sf.requests if r.url.path == "/oauth/token"]) == (1 if rig.cfg.token_flow == "saml-keyvault" else 0)
    statuses = {c.status for c in rig.ev.calls}
    assert 401 not in statuses and 403 not in statuses  # the only refusals are the two deliberate validation failures (400)


# -- the CLI: consent, dry run, evidence, purge ---------------------------------------------------------------------------

def test_write_path_refuses_without_consent_and_makes_no_call(tmp_path, capsys):
    assert cli.main(["--fake", "write-path", "--evidence-dir", str(tmp_path / "e")]) == 2
    err = capsys.readouterr().err
    assert "--write-consent" in err and "Lorence" in err and "workflows or notifications" in err
    assert not (tmp_path / "e").exists()


@pytest.mark.parametrize("bad", ["yes", "Lorence", "Lorence, 2026-12-01", "Lorence, , Teams", " , , ", "x, y, " + "z" * 300])
def test_a_consent_that_isnt_a_who_date_channel_reference_is_refused(tmp_path, capsys, bad):
    assert cli.main(["--fake", "write-path", "--write-consent", bad, "--evidence-dir", str(tmp_path / "e")]) == 2
    assert "--write-consent" in capsys.readouterr().err and not (tmp_path / "e").exists()


def test_the_consent_reference_is_written_into_the_report(tmp_path):
    assert cli.main(["--fake", "write-path", "--write-consent", "  Rizing (Chandrakala) , 2026-12-01 ,  email ", "--evidence-dir", str(tmp_path / "e")]) == 0
    (md,) = (tmp_path / "e").glob("*-write-path.md")
    (js,) = (tmp_path / "e").glob("*-write-path.json")
    assert "Write consent (who, date, channel): **Rizing (Chandrakala), 2026-12-01, email**" in md.read_text()
    assert json.loads(js.read_text())["write_consent"] == "Rizing (Chandrakala), 2026-12-01, email"
    # a dry run needs no consent, and records it only if given
    assert cli.main(["--fake", "write-path", "--dry-run", "--evidence-dir", str(tmp_path / "d")]) == 0
    assert "write_consent" not in json.loads(next((tmp_path / "d").glob("*.json")).read_text())
    assert cli.main(["--fake", "write-path", "--dry-run", "--write-consent", CONSENT, "--evidence-dir", str(tmp_path / "d2")]) == 0
    assert json.loads(next((tmp_path / "d2").glob("*.json")).read_text())["write_consent"] == CONSENT


def test_dry_run_lists_every_create_change_and_delete_and_calls_nothing(tmp_path, capsys, monkeypatch):
    sent = []
    monkeypatch.setattr(commands.WritePath, "_post_goal", lambda *a, **k: sent.append(1))
    assert cli.main(["--fake", "write-path", "--dry-run", "--extended", "--evidence-dir", str(tmp_path / "e")]) == 0
    out = capsys.readouterr().out
    assert out.count("CREATE") == 4 and out.count("CHANGE") == 3 and out.count("DELETE") == 1 and "MERGE" in out and "UPSERT" in out and "$batch" in out
    assert re.search(r"\[sf:poc [0-9a-f]{8}\]", out) and not sent
    (report,) = list((tmp_path / "e").glob("*-write-path.md"))
    assert "Dry run" in report.read_text() and "no call made" in report.read_text()


def test_the_cli_commands_each_write_a_dated_markdown_and_json_report(tmp_path, capsys):
    for c in ("roundtrip", "read-surface", "sensitive"):
        assert cli.main(["--fake", c, "--evidence-dir", str(tmp_path / "e")]) == 0
    assert cli.main(["--fake", "write-path", "--write-consent", CONSENT, "--extended", "--evidence-dir", str(tmp_path / "e")]) == 0
    names = sorted(p.name for p in (tmp_path / "e").iterdir())
    assert len(names) == 8 and all(re.match(r"^\d{8}T\d{6}Z-(roundtrip|read-surface|sensitive|write-path)\.(md|json)$", n) for n in names)
    out = capsys.readouterr().out
    assert "Keep it on an encrypted disk; delete after filing: npm run sf:poc -- purge-evidence" in out
    j = json.loads(next((tmp_path / "e").glob("*-write-path.json")).read_text())
    assert j["shape_only"] is True and j["mode"].startswith("FAKE") and j["test_user"].startswith("h:")


def test_purge_evidence_needs_yes_and_deletes_only_our_files(tmp_path, capsys):
    e = tmp_path / "e"
    assert cli.main(["--fake", "roundtrip", "--evidence-dir", str(e)]) == 0
    (e / "notes.txt").write_text("mine")
    (e / "20261125T000000Z-not-ours.md").write_text("mine")
    assert cli.main(["purge-evidence", "--evidence-dir", str(e)]) == 2  # no --yes: nothing deleted
    assert len(list(e.glob("*roundtrip*"))) == 2
    assert cli.main(["purge-evidence", "--evidence-dir", str(e), "--yes"]) == 0
    assert sorted(p.name for p in e.iterdir()) == ["20261125T000000Z-not-ours.md", "notes.txt"]
    assert cli.main(["purge-evidence", "--evidence-dir", str(tmp_path / "none"), "--yes"]) == 0  # nothing there is fine


def test_the_evidence_folder_is_git_ignored():
    ignore = (Path(__file__).resolve().parents[2] / ".gitignore").read_text()
    assert re.search(r"^evidence/$", ignore, re.M)


# -- evidence redaction -------------------------------------------------------------------------------------------------------

def test_endpoint_and_query_shapes_drop_ids_and_values_and_headers_drop_credentials():
    assert evidence.endpoint_shape("/odata/v2/Goal_7(1001L)") == "/odata/v2/Goal_7(<id>)"
    assert evidence.endpoint_shape("/odata/v2/User('ken')") == "/odata/v2/User('<s>')"
    q = evidence.query_shape({"$filter": "userId eq 'noor' and x eq 'o''neil'", "$select": "id,name", "secret": "abc", "$top": "1"})
    assert q == {"$filter": "userId eq '<s>' and x eq '<s>'", "$select": "id,name", "secret": "<omitted>", "$top": "1"}
    h = evidence.clean_headers(httpx.Headers({"Authorization": "Bearer X", "Set-Cookie": "s=1", "X-CSRF-Token": "t", "Retry-After": "3", "Content-Type": "a/b"}))
    assert h == {"retry-after": "3", "content-type": "a/b"}


def test_hashed_ids_differ_per_run_and_never_contain_the_id(tmp_path):
    a = Evidence(tmp_path, "t", fake=True, flow="x", host="h", user_id="u", plans=(1,))
    b = Evidence(tmp_path, "t", fake=True, flow="x", host="h", user_id="u", plans=(1,))
    assert a.hid("ken") == a.hid("ken") and a.hid("ken") != b.hid("ken") and "ken" not in a.hid("ken")


# -- no secret reaches the console, the logs or the evidence files ---------------------------------------------------------------

def test_no_token_assertion_key_cookie_or_authorization_reaches_output_logs_or_evidence_files(tmp_path, port, capsys, caplog, monkeypatch):
    import logging

    caplog.set_level(logging.DEBUG)
    worlds: list[fakes.FakeWorld] = []
    real_make, real_write = fakes.make_world, fakes.write_config

    def make(**kw):
        worlds.append(real_make(redirect_port=port, **kw))
        return worlds[-1]

    monkeypatch.setattr(fakes, "make_world", make)
    monkeypatch.setattr(fakes, "write_config", lambda w, f, p=port: real_write(w, f, port))
    e = tmp_path / "e"
    for flow in ("saml-keyvault", "ias"):
        for argv in (["check"], ["roundtrip"], ["read-surface"], ["sensitive"], ["write-path", "--write-consent", CONSENT, "--extended"]):
            assert cli.main(["--fake", "--flow", flow, *argv, "--evidence-dir", str(e)]) == 0
    saml, ias = worlds[0], [w for w in worlds if w.flow == "ias"][0]
    canaries: set[str] = set()
    for w in worlds:
        canaries |= {w.pem().decode(), "".join(w.pem().decode().splitlines()[1:-1]), w.pem().decode().splitlines()[1], "JSESSIONID=CANARYcookie", "CANARYcookie"}
        if w.ias:
            canaries |= set(w.ias.issued)
            for r in w.ias.requests:
                if r.method == "POST":
                    from urllib.parse import parse_qs

                    canaries |= {v[0] for k, v in parse_qs(r.content.decode()).items() if len(v[0]) > 40}
        for r in w.sf.requests:
            if r.url.path == "/oauth/token":
                from urllib.parse import parse_qs

                canaries |= {parse_qs(r.content.decode())["assertion"][0]}
            auth = r.headers.get("authorization", "")
            if auth:
                canaries.add(auth)
                canaries.add(auth.removeprefix("Bearer "))
    canaries |= set(saml.sf.tokens)
    assert len(canaries) > 12 and all(len(c) > 8 for c in canaries)  # tokens, assertions, a key in three forms, a cookie: really in play
    out = capsys.readouterr()
    streams = {"stdout": out.out, "stderr": out.err, "logs": "\n".join(r.getMessage() for r in caplog.records)}
    for p in sorted(e.iterdir()):
        streams[p.name] = p.read_text()
    assert len(streams) > 20  # 10 runs, a .md and a .json each, never overwriting one another
    leaks = {name: [c[:12] for c in canaries if c in text] for name, text in streams.items()}
    assert {k: v for k, v in leaks.items() if v} == {}
    # the control: the detector sees a canary when one is planted
    planted = streams["stdout"] + sorted(canaries, key=len)[-1]
    assert any(c in planted for c in canaries)
    assert not re.search(r"authorization:|bearer ey|\"authorization\"", "\n".join(v for k, v in streams.items() if k.endswith(".md")), re.I)
    # a harness failure leaves a report too, and still no secret in it
    assert "CANARY" not in "".join(streams.values())


# -- --assertion-token id|access (IAS) ---------------------------------------------------------------------------------------------

@pytest.fixture(params=["id", "access"])
def kind(request) -> str:
    return request.param


def exchanges(world) -> list[httpx.Request]:
    """The jwt-bearer exchange requests (not the sign-in's code redemption, which also names jwt-bearer in its client assertion type)."""
    from urllib.parse import parse_qs

    return [r for r in world.ias.requests if r.method == "POST" and parse_qs(r.content.decode()).get("grant_type") == ["urn:ietf:params:oauth:grant-type:jwt-bearer"]]


def test_either_ias_token_works_as_the_assertion_and_the_subject_is_read_from_it(tmp_path, port, kind):
    rig = Rig(tmp_path, port, "ias")
    steps = run(rig.cfg, ias_http=rig.world.ias_http, sf_http=rig.world.sf_http, open_browser=rig.browser(), announce=lambda s: None, assertion_token=kind)
    assert all(s.status == OK for s in steps), steps
    detail = next(s.detail for s in steps if s.name == "user IAS token")
    assert ("access_token" if kind == "access" else "id_token") in detail
    from urllib.parse import parse_qs

    assertion = parse_qs(exchanges(rig.world)[0].content.decode())["assertion"][0]
    assert "nonce" in jwt_claims(assertion) if kind == "id" else "scope" in jwt_claims(assertion)  # the id_token carries the nonce, the access token the scope


def test_subject_mismatch_is_refused_with_each_assertion_token(tmp_path, port, kind):
    from app.connectors.successfactors.ias_exchange import sign_jwt  # noqa: F401

    rig = Rig(tmp_path, port, "ias")
    # (a) the person who signed in isn't the one we act as (--as): refused before anything is exchanged
    steps = run(replace(rig.cfg, user_id="ken"), ias_http=rig.world.ias_http, sf_http=rig.world.sf_http, open_browser=rig.browser(), announce=lambda s: None, assertion_token=kind)
    assert steps[-1].name == "token subject" and steps[-1].status == FAIL and "subject_mismatch" in steps[-1].detail
    assert exchanges(rig.world) == []
    # (b) IAS exchanges the token but the result names someone else: refused, not used
    (tmp_path / "b").mkdir()
    p2 = free_port()
    LOOPBACK_PORTS.add(p2)
    rig2 = Rig(tmp_path / "b", p2, "ias")
    rig2.world.ias.access_user_override = "ken"
    steps2 = run(rig2.cfg, ias_http=rig2.world.ias_http, sf_http=rig2.world.sf_http, open_browser=rig2.browser(), announce=lambda s: None, assertion_token=kind)
    assert steps2[-1].name == "token exchange" and steps2[-1].status == FAIL and "subject_mismatch" in steps2[-1].detail and rig2.world.sf.requests == []


def test_an_opaque_access_token_cant_be_the_assertion_and_says_how_to_fix_it(tmp_path, port):
    rig = Rig(tmp_path, port, "ias")
    rig.world.ias.opaque_login_access_token = True
    steps = run(rig.cfg, ias_http=rig.world.ias_http, sf_http=rig.world.sf_http, open_browser=rig.browser(), announce=lambda s: None, assertion_token="access")
    assert steps[-1].name == "user IAS token" and steps[-1].status == FAIL and "login-access-token-not-jwt" in steps[-1].detail


def test_the_cli_takes_assertion_token_and_a_token_file_of_either_kind(tmp_path, port, capsys, kind):
    rig = Rig(tmp_path, port, "ias")
    f = tmp_path / "t.jwt"
    f.write_text((rig.world.ias.access_token_for if kind == "access" else rig.world.ias.id_token_for)(fakes.SUBJECT, fakes.CLIENT_ID))
    steps = run(rig.cfg, ias_http=rig.world.ias_http, sf_http=rig.world.sf_http, user_token_file=str(f), announce=lambda s: None, assertion_token=kind)
    assert all(s.status == OK for s in steps) and "used as the assertion" in steps[1].detail
    assert cli.parser().parse_args(["--assertion-token", "access"]).assertion_token == "access" and cli.parser().parse_args([]).assertion_token == "id"
    mismatch = rig.world.ias.id_token_for(fakes.SUBJECT, fakes.CLIENT_ID)
    f.write_text(mismatch if kind == "id" else rig.world.ias.access_token_for(fakes.SUBJECT, fakes.CLIENT_ID))
    bad = run(replace(rig.cfg, user_id="ken"), ias_http=rig.world.ias_http, sf_http=rig.world.sf_http, user_token_file=str(f), announce=lambda s: None, assertion_token=kind)
    assert bad[-1].name == "token subject" and "subject_mismatch" in bad[-1].detail


def test_the_committed_sample_report_is_a_fake_shape_only_report():
    sample = (Path(__file__).resolve().parents[2] / "docs" / "sf-auth" / "sample-evidence-fake-write-path.md").read_text()
    assert "FAKE" in sample and "Shape only" in sample and "Write consent (who, date, channel)" in sample and "Cleanup" in sample and "Calls (Authorization stripped" in sample
    assert not re.search(r"bearer ey|authorization:|JSESSIONID|BEGIN [A-Z ]*KEY", sample, re.I)


# -- the leftover check pages through all of the user's goals ------------------------------------------------------------------

def test_the_leftover_check_pages_so_a_goal_on_a_later_page_is_found(tmp_path, port):
    rig = Rig(tmp_path, port, "saml-keyvault", page_size=20)  # the test user's plan holds more than one page of goals
    ctx = rig.ctx()
    wp = commands.WritePath(ctx, "abc12345")
    # the test user has 45 other goals in the plan (3 pages of 20), and a goal tagged with the marker, created outside this
    # run's bookkeeping (a call whose reply was lost), lands on the LAST page
    rig.world.sf.goals[7] += [{"id": str(9100 + i), "userId": "noor", "type": "user", "name": f"filler {i}", "metric": "m", "state": "On Track", "modifier": "noor"} for i in range(45)]
    rig.world.sf.goals[7].append({"id": "9001", "userId": "noor", "type": "user", "name": "[sf:poc abc12345] stray", "metric": "m", "state": "On Track", "modifier": "noor"})
    assert wp._leftovers() == [9001]
    pages = [c for c in rig.ev.calls if "cleanup check" in (c.note or "")]
    assert len(pages) >= 3 and pages[0].note.endswith("(page 1)") and any("page 3" in (c.note or "") for c in pages)  # it followed __next
    # and a clean user is reported clean after the same walk
    rig.world.sf.goals[7] = [g for g in rig.world.sf.goals[7] if g["id"] != "9001"]
    rig.ev.calls.clear()
    assert wp._leftovers() == [] and len([c for c in rig.ev.calls if "cleanup check" in (c.note or "")]) >= 3


def test_a_cleanup_that_deletes_what_the_paged_check_finds_ends_clean_and_one_that_cant_does_not(tmp_path, port):
    rig = Rig(tmp_path, port, "saml-keyvault", page_size=2)  # noor has 2 goals + the run's own: several pages of 2
    ctx = rig.ctx()
    commands.write_path(ctx, "abc12345", extended=False)  # a normal run on a multi-page plan: every created goal is deleted
    assert rig.by()["cleanup"][0] == OK
    (tmp_path / "b").mkdir()
    rig2 = Rig(tmp_path / "b", port, "saml-keyvault", page_size=2)
    ctx2 = rig2.ctx()
    rig2.world.sf.inject("DELETE", "/odata/v2/Goal_", httpx.Response(500, json={}), times=20)
    commands.write_path(ctx2, "abc12345", extended=False)
    status, detail = rig2.by()["cleanup"]
    assert status == FAIL and "LEFT BEHIND" in detail  # found on the last page


def test_a_paging_link_outside_the_api_server_is_not_followed(tmp_path, port):
    rig = Rig(tmp_path, port, "saml-keyvault")
    ctx = rig.ctx()
    with pytest.raises(ValueError, match="outside the API server"):
        ctx.sf.follow("https://evil.invalid/odata/v2/Goal_7?$skiptoken=1")
    rig.world.sf.inject("GET", "Goal_7", httpx.Response(200, json={"d": {"results": [], "__next": "https://evil.invalid/x"}}))
    assert commands.WritePath(ctx, "m")._leftovers() == [-1]  # couldn't check: never "clean"
