"""jd_export and jd_check_config. Offline; check-config makes no call at all."""

from __future__ import annotations

import io
import json
from datetime import datetime, timedelta, timezone

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from app.connectors import con18
from app.connectors.graph.fake_library import FakeLibrary
from conftest import migrated_engine
from app.jobs import jd_check_config, jd_export
from app.jobs.refresh_content import run as refresh
from app.rolecontext.jd_fixtures import JD_FIXTURES
from app.rolecontext.model import OK


def _pair(tmp_path, name="a"):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "jd-test")])
    now = datetime.now(timezone.utc)
    cert = x509.CertificateBuilder().subject_name(subject).issuer_name(subject).public_key(key.public_key()).serial_number(1).not_valid_before(now).not_valid_after(now + timedelta(days=2)).sign(key, hashes.SHA256())
    c, k = tmp_path / f"{name}.crt", tmp_path / f"{name}.key"
    c.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    k.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    return c, k


def live_env(tmp_path, **over):
    c, k = _pair(tmp_path)
    env = {
        "JD_MODE": "live", "JD_TENANT_ID": "tenant-canary-1", "JD_CLIENT_ID": "client-canary-2", "JD_CLIENT_CERT_PATH": str(c),
        "JD_CLIENT_KEY_PATH": str(k), "JD_SITE_HOST": "contoso.sharepoint.com", "JD_SITE_PATH": "/sites/careers", "JD_LIBRARY_NAME": "Library-canary-3",
        "GOAL_COACH_DB_URL": f"sqlite:///{tmp_path}/x.db",
    }
    env.update(over)
    return {k: v for k, v in env.items() if v is not None}


def check(env):
    out = io.StringIO()
    code = jd_check_config.run([], env, out)
    return code, out.getvalue()


def test_check_config_mock_passes_and_says_it_is_the_mock():
    code, text = check({})
    assert code == 0 and "the MOCK configuration" in text and "FAIL" not in text and "All checks passed" in text


def test_check_config_live_all_good(tmp_path):
    code, text = check(live_env(tmp_path))
    assert code == 0, text
    for name in ("JD_TENANT_ID", "JD_CLIENT_ID", "JD_LIBRARY_NAME", "JD_SITE_HOST", "JD_SITE_PATH"):
        assert f"PASS  {name}" in text
    assert "form a pair" in text and "CON18" in text


def test_check_config_makes_no_call_and_prints_no_values(tmp_path):
    env = live_env(tmp_path)
    code, text = check(env)  # the autouse guard fails any socket or real transport
    for value in ("tenant-canary-1", "client-canary-2", "Library-canary-3", env["JD_CLIENT_KEY_PATH"], env["JD_CLIENT_CERT_PATH"], "contoso"):
        assert value not in text


@pytest.mark.parametrize("name", ["JD_TENANT_ID", "JD_CLIENT_ID", "JD_CLIENT_CERT_PATH", "JD_CLIENT_KEY_PATH", "JD_LIBRARY_NAME", "JD_SITE_HOST", "JD_SITE_PATH"])
def test_check_config_names_a_missing_variable(tmp_path, name):
    code, text = check(live_env(tmp_path, **{name: None}))
    assert code == 1 and f"FAIL  {name} is missing" in text


def test_a_site_id_replaces_host_and_path(tmp_path):
    code, text = check(live_env(tmp_path, JD_SITE_HOST=None, JD_SITE_PATH=None, JD_SITE_ID="site-id-canary"))
    assert code == 0 and "site-id-canary" not in text


@pytest.mark.parametrize(
    "name,value",
    [("JD_SITE_HOST", "https://contoso.sharepoint.com"), ("JD_SITE_HOST", "contoso.sharepoint.com/sites/x"), ("JD_SITE_PATH", "sites/careers"),
     ("JD_FOLDER", "../up"), ("JD_TIMEOUT_S", "soon")],
)
def test_check_config_fails_a_malformed_value_by_name(tmp_path, name, value):
    code, text = check(live_env(tmp_path, **{name: value}))
    assert code == 1 and f"FAIL  {name} is malformed" in text and value not in text


def test_check_config_catches_a_key_that_is_not_the_certificates(tmp_path):
    _, other_key = _pair(tmp_path, "other")
    code, text = check(live_env(tmp_path, JD_CLIENT_KEY_PATH=str(other_key)))
    assert code == 1 and "FAIL  JD_CLIENT_KEY_PATH does not match JD_CLIENT_CERT_PATH" in text


def test_check_config_catches_missing_unreadable_and_garbage_files(tmp_path):
    code, text = check(live_env(tmp_path, JD_CLIENT_CERT_PATH=str(tmp_path / "nope.crt")))
    assert code == 1 and "JD_CLIENT_CERT_PATH is not a readable PEM certificate" in text
    junk = tmp_path / "junk.key"
    junk.write_text("not a key")
    code, text = check(live_env(tmp_path, JD_CLIENT_KEY_PATH=str(junk)))
    assert code == 1 and "JD_CLIENT_KEY_PATH is not a readable" in text and "not a key" not in text


def test_check_config_validates_the_headings_and_aliases_files(tmp_path):
    bad = tmp_path / "bad.yaml"
    bad.write_text("aliases: [not, a, map]\nheadings: {{{")
    code, text = check(live_env(tmp_path, JD_HEADINGS_FILE=str(bad), JD_ALIASES_FILE=str(bad)))
    assert code == 1 and "FAIL  JD_HEADINGS_FILE does not load" in text and "FAIL  JD_ALIASES_FILE does not load" in text
    assert "not, a, map" not in text
    assert check(live_env(tmp_path, JD_HEADINGS_FILE=str(tmp_path / "missing.yaml")))[0] == 1


def test_check_config_flags_a_successfactors_credential(tmp_path):
    code, text = check(live_env(tmp_path, SF_KEYVAULT_KEY_ID="kv-canary"))
    assert code == 1 and "FAIL  CON18: SF_KEYVAULT_KEY_ID must not be set" in text and "kv-canary" not in text


def test_check_config_does_not_set_the_cron_flag(monkeypatch):
    monkeypatch.setattr(con18, "_cron", False)
    check({})
    assert con18._cron is False


def test_check_config_bad_mode_and_bad_db_url():
    assert check({"JD_MODE": "maybe"})[0] == 1
    code, text = check({"GOAL_COACH_DB_URL": "not a url"})
    assert code == 1 and "FAIL  GOAL_COACH_DB_URL" in text


# -- export ---------------------------------------------------------------------------------------------------------


@pytest.fixture
def filled(tmp_path, monkeypatch):
    monkeypatch.setattr(con18, "_cron", False)
    url = f"sqlite:///{tmp_path}/jd.db"
    code = refresh(["--fake"], {"GOAL_COACH_DB_URL": url}, out=io.StringIO(), err=io.StringIO(), modules=(), fake_library=FakeLibrary(), engine=migrated_engine(url))
    assert code == 0
    return {"GOAL_COACH_DB_URL": url}


def export(env, *argv):
    out, err = io.StringIO(), io.StringIO()
    code = jd_export.run(list(argv), env, out, err)
    return code, out.getvalue(), err.getvalue()


def test_export_json_has_the_model_shape_and_only_ok_contexts(filled):
    code, text, _ = export(filled, "--json", "--fake")
    data = json.loads(text)
    assert code == 0
    ok_titles = sorted(f.filename.removesuffix(".docx") for f in JD_FIXTURES if f.expect_status == OK)
    assert sorted(c["source_title"] for c in data["contexts"]) == ok_titles
    for c in data["contexts"]:
        assert set(c) == {"source_title", "source_version", "summary", "responsibilities", "skills"}  # no job_title
        assert c["source_version"] == "2026-11-01"
    statuses = {r["title"]: (r["status"], r["reason"]) for r in data["rejected"]}
    assert statuses["Network Planner"] == ("rejected", "salary") and statuses["Broken File"] == ("rejected", "unreadable")
    assert statuses["Program Manager"] == ("ambiguous", "duplicate_title")
    assert all(set(r) == {"title", "status", "reason"} for r in data["rejected"])


def test_export_matches_the_mock_personas_titles_with_the_alias_map(filled):
    data = json.loads(export(filled, "--json", "--fake")[1])
    by_title = {r["title"]: r for r in data["sf_titles"]}
    assert by_title["Data Engineer"]["outcome"] == "matched" and by_title["Data Engineer"]["via"] == "exact"
    assert by_title["Cargo Account Manager"]["via"] == "alias"
    assert by_title["Manager, Data Engineering"] == {"title": "Manager, Data Engineering", "outcome": "unmatched", "via": None, "reason": "no_match"}


def test_export_text_form_and_empty_database(filled, tmp_path):
    code, text, _ = export(filled, "--fake")
    assert code == 0 and "Stored role contexts that would reach the model: 9" in text and "Rejected or unusable files: 16" in text
    assert "Cargo Account Manager: matched (via alias)" in text
    code, text, _ = export({"GOAL_COACH_DB_URL": f"sqlite:///{tmp_path}/none.db"}, "--fake")
    assert code == 0 and "model: 0" in text and "no_match" in text
    assert not (tmp_path / "none.db").exists()  # reading creates nothing


def test_export_live_reads_titles_from_a_file_and_needs_no_credential(filled, tmp_path):
    titles = tmp_path / "titles.txt"
    titles.write_text("# sf titles\nData Engineer\n\nCabin Crew Lead\n")
    code, text, _ = export({**filled, "JD_MODE": "live"}, "--json", "--titles", str(titles))
    rows = json.loads(text)["sf_titles"]
    assert [r["outcome"] for r in rows] == ["matched", "unmatched"]
    code, text, _ = export({**filled, "JD_MODE": "live"}, "--json")
    assert json.loads(text)["sf_titles"] is None


def test_export_does_not_write_the_database(filled):
    from app.rolecontext.store import RoleContextRepo

    engine = migrated_engine(filled["GOAL_COACH_DB_URL"])
    before = RoleContextRepo(engine).all()
    export(filled, "--json", "--fake")
    assert RoleContextRepo(engine).all() == before
