"""Phase 1 and 3 of the port: secrets as files, probes outside /api, docs off, security headers."""

from __future__ import annotations

import logging

import pytest
from fastapi.testclient import TestClient

from app import llm
from app.connectors import config as connector_config
from app.secret_files import SecretConfigError, read_secret
from app.settings import Settings
from app.telemetry import otlp
from app.web import create_app

SECRET_NAMES = ("ANTHROPIC_FOUNDRY_API_KEY", "SMARTSHEET_ACCESS_TOKEN", "GOAL_COACH_DB_URL", "LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY")


def secret_file(tmp_path, name: str, value: str) -> str:
    p = tmp_path / name
    p.write_text(value + "\n")
    return str(p)


def production_env(tmp_path) -> dict[str, str]:
    return (
        {
            "GOAL_COACH_ENV": "production",
            "GOAL_COACH_DB_URL_FILE": secret_file(tmp_path, "db", f"sqlite:///{tmp_path}/p.db"),
            "ANTHROPIC_FOUNDRY_API_KEY_FILE": secret_file(tmp_path, "foundry", "foundry-key-value"),
            "ANTHROPIC_FOUNDRY_RESOURCE": "example-resource",
            "SMARTSHEET_MODE": "live",
            "SMARTSHEET_SHEET_ID": "42",
            "SMARTSHEET_ACCESS_TOKEN_FILE": secret_file(tmp_path, "smartsheet", "smartsheet-token-value"),
            "GRAPH_MODE": "live",
            "GRAPH_TENANT_ID": "t",
            "GRAPH_CLIENT_ID": "c",
            "GRAPH_SITE_HOST": "h",
            "GRAPH_SITE_PATH": "/s",
            "GRAPH_ITEM_PATH": "f.xlsx",
            "GRAPH_CLIENT_CERT_PATH": "/run/secrets/graph.crt",
            "GRAPH_CLIENT_KEY_PATH": "/run/secrets/graph.key",
            "LANGFUSE_PUBLIC_KEY_FILE": secret_file(tmp_path, "pk", "pk-lf-prod"),
            "LANGFUSE_SECRET_KEY_FILE": secret_file(tmp_path, "sk", "sk-lf-prod"),
        }
    )


def test_with_production_like_config_every_secret_comes_from_a_file_and_none_is_in_the_environment(tmp_path):
    env = production_env(tmp_path)
    assert not [n for n in SECRET_NAMES if n in env]  # the production-like environment holds only paths
    assert read_secret(env, "GOAL_COACH_DB_URL") == f"sqlite:///{tmp_path}/p.db"
    assert llm.load_settings(env).deployment and llm._api_key(env) == "foundry-key-value"
    assert connector_config.load_smartsheet(env).access_token == "smartsheet-token-value"
    assert connector_config.load_graph(env).cert_path is not None
    assert otlp.config_from_env(env).headers  # both Langfuse keys, from files


@pytest.mark.parametrize("name", SECRET_NAMES)
@pytest.mark.parametrize("where", ["nonprod", "production"])
def test_a_secret_value_in_a_production_like_environment_is_refused_not_read(tmp_path, name, where):
    env = {**production_env(tmp_path), "GOAL_COACH_ENV": where}
    del env[f"{name}_FILE"]
    env[name] = "leaked-value"
    with pytest.raises(SecretConfigError, match=name) as e:
        read_secret(env, name)
    assert "leaked-value" not in str(e.value)


def test_settings_reads_the_database_url_from_the_file_and_refuses_a_leftover_bare_one(tmp_path, monkeypatch):
    monkeypatch.delenv("GOAL_COACH_AUTO_MIGRATE", raising=False)  # the test suite sets it; a production environment refuses it
    env = production_env(tmp_path)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    assert Settings().db_url == f"sqlite:///{tmp_path}/p.db"
    monkeypatch.setenv("GOAL_COACH_DB_URL", "sqlite:///should-not-be-read.db")
    with pytest.raises(SecretConfigError, match="GOAL_COACH_DB_URL or GOAL_COACH_DB_URL_FILE, not both"):
        Settings()


def test_a_secret_file_must_be_readable_and_non_empty(tmp_path):
    assert read_secret({"X_FILE": secret_file(tmp_path, "x", "  from-file  ")}, "X") == "from-file"
    with pytest.raises(SecretConfigError, match="X_FILE can't be read"):
        read_secret({"X_FILE": str(tmp_path / "missing")}, "X")
    with pytest.raises(SecretConfigError, match="X_FILE is empty"):
        read_secret({"X_FILE": secret_file(tmp_path, "empty", " ")}, "X")
    assert read_secret({}, "X") is None


@pytest.mark.parametrize("env", ["local", "demo", "nonprod", "production"])
def test_the_name_and_its_file_together_are_refused_in_every_mode(tmp_path, env):
    with pytest.raises(SecretConfigError, match="Set X or X_FILE, not both") as e:
        read_secret({"GOAL_COACH_ENV": env, "X": "hunter2", "X_FILE": secret_file(tmp_path, "x", "v")}, "X")
    assert "hunter2" not in str(e.value)


def test_a_bare_env_secret_is_allowed_in_local_warned_in_demo_and_refused_in_nonprod_and_production(caplog):
    with caplog.at_level(logging.WARNING, logger="goal_coach.secrets"):
        assert read_secret({"X": "hunter2"}, "X") == "hunter2"  # local is the default
        assert read_secret({"X": "hunter2", "GOAL_COACH_ENV": "local"}, "X") == "hunter2"
        assert not caplog.records
        assert read_secret({"X": "hunter2", "GOAL_COACH_ENV": "demo"}, "X") == "hunter2"
    assert [r.getMessage() for r in caplog.records] == ["X is set in the environment in demo: mount the secret as a file and set X_FILE instead."]
    for env in ("nonprod", "production"):
        with pytest.raises(SecretConfigError, match=f"X is set in the environment, which {env} refuses") as e:
            read_secret({"X": "hunter2", "GOAL_COACH_ENV": env}, "X")
        assert "hunter2" not in str(e.value)
    assert "hunter2" not in caplog.text


AZURE_SECRETS = ("AZURE_CLIENT_SECRET", "AZURE_CLIENT_CERTIFICATE_PASSWORD", "AZURE_PASSWORD")
WORKLOAD_IDENTITY = {"AZURE_CLIENT_ID": "c", "AZURE_TENANT_ID": "t", "AZURE_FEDERATED_TOKEN_FILE": "/var/run/secrets/azure/tokens/azure-identity-token"}


@pytest.mark.parametrize("name", AZURE_SECRETS)
@pytest.mark.parametrize("env", ["demo", "nonprod", "production"])
def test_an_azure_secret_in_the_environment_refuses_to_start_outside_local(name, env, monkeypatch):
    monkeypatch.setenv("GOAL_COACH_ENV", env)
    monkeypatch.setenv(name, "s3cret")
    with pytest.raises(SecretConfigError, match=name) as e:
        Settings(db_url="sqlite:///x.db")
    assert "s3cret" not in str(e.value)


def test_azure_secrets_are_tolerated_locally_and_the_workload_identity_variables_are_allowed(tmp_path):
    from app.secret_files import check_azure_env

    check_azure_env({"AZURE_CLIENT_SECRET": "s"})  # local: az login, a developer's own setup
    check_azure_env({"GOAL_COACH_ENV": "production", **WORKLOAD_IDENTITY})


def test_outside_local_the_key_vault_credential_is_the_workload_identity_only(tmp_path):
    from azure.identity import DefaultAzureCredential, WorkloadIdentityCredential

    from app.connectors.successfactors.signing import azure_credential

    token = tmp_path / "token"
    token.write_text("jwt")
    env = {"GOAL_COACH_ENV": "production", **WORKLOAD_IDENTITY, "AZURE_FEDERATED_TOKEN_FILE": str(token)}
    assert type(azure_credential(env)) is WorkloadIdentityCredential
    with pytest.raises(SecretConfigError, match="AZURE_CLIENT_SECRET"):
        azure_credential({**env, "AZURE_CLIENT_SECRET": "s"})
    assert isinstance(azure_credential({}), DefaultAzureCredential)  # local


def test_bad_environment_name_is_refused():
    with pytest.raises(SecretConfigError, match="GOAL_COACH_ENV"):
        read_secret({"X": "v", "GOAL_COACH_ENV": "prod-ish"}, "X")


def test_there_is_no_default_database_outside_local(monkeypatch):
    monkeypatch.delenv("GOAL_COACH_DB_URL", raising=False)
    monkeypatch.setenv("GOAL_COACH_ENV", "production")
    with pytest.raises(SecretConfigError, match="no default database"):
        Settings()


def app_client(tmp_path, env: str, **kw) -> TestClient:
    settings = Settings(app_env=env, db_url=f"sqlite:///{tmp_path}/t.db", dist_dir=kw.get("dist"), scripted_delay=False)
    return TestClient(create_app(settings))


def test_probes_are_outside_api_and_not_in_the_openapi_document(tmp_path):
    with app_client(tmp_path, "local") as c:
        assert c.get("/healthz").json() == {"status": "ok"}
        assert c.get("/readyz").json() == {"status": "ready"}
        paths = c.get("/api/openapi.json").json()["paths"]
        assert not any(p.startswith(("/healthz", "/readyz")) for p in paths)


def test_readyz_is_503_without_detail_when_the_database_is_down(tmp_path):
    with app_client(tmp_path, "local") as c:
        class Down:
            def connect(self):
                raise RuntimeError("secret-host-name:5432 refused")

        c.app.state.engine = Down()
        r = c.get("/readyz")
        assert r.status_code == 503 and r.json() == {"status": "unavailable"} and "secret-host" not in r.text
        assert c.get("/healthz").status_code == 200  # liveness doesn't depend on the database


@pytest.mark.parametrize(("env", "docs"), [("local", True), ("demo", True), ("nonprod", False), ("production", False)])
def test_openapi_ui_is_on_only_for_local_and_demo(tmp_path, env, docs):
    with app_client(tmp_path, env) as c:
        assert (c.get("/api/docs").status_code == 200) is docs
        assert (c.get("/api/openapi.json").status_code == 200) is docs


def test_security_headers_on_api_and_static_and_hsts_only_when_not_local(tmp_path):
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<!doctype html><title>x</title>")
    for env, hsts in (("local", False), ("production", True)):
        with app_client(tmp_path, env, dist=dist) as c:
            for path in ("/", "/api/health", "/api/nope", "/healthz"):
                h = c.get(path).headers
                assert "frame-ancestors 'none'" in h["content-security-policy"] and "script-src 'self'" in h["content-security-policy"]
                assert "'unsafe-inline'" not in h["content-security-policy"] and "'unsafe-eval'" not in h["content-security-policy"]
                assert h["x-content-type-options"] == "nosniff" and h["referrer-policy"] == "no-referrer"
                assert ("strict-transport-security" in h) is hsts
    with app_client(tmp_path, "demo") as c:  # the OpenAPI UI can't be framed either, and needs its CDN scripts
        assert c.get("/api/docs").headers["content-security-policy"] == "frame-ancestors 'none'"
