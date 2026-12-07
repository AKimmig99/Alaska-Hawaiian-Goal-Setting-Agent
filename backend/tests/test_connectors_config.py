"""Connector config: mock by default, fail closed when live is half-configured, secrets never shown."""

from __future__ import annotations

import pytest
from conftest import migrated_engine

from app.connectors import config
from app.connectors.errors import ConnectorConfigError

SF_LIVE = {
    "SF_MODE": "live",
    "SF_API_BASE_URL": "https://api.example.invalid/",
    "SF_COMPANY_ID": "COMPANY",
    "SF_CLIENT_ID": "client-secretish",
    "SF_TOKEN_FLOW": "saml-keyvault",
    "SF_KEYVAULT_KEY_ID": "https://kv.invalid/keys/sf/v1",
    "SF_SAML_CERT_PATH": "/keys/sf.crt",
    "SF_SAML_ISSUER": "goal-coach",
    "SF_SAML_AUDIENCE": "www.successfactors.com",
    "SF_PLAN_YEARS": "7:2027, 6:2026",
    "SF_INITIATIVES_PROPERTY": "cust_initiatives",
}


def test_everything_is_mock_by_default():
    c = config.load({})
    assert (c.sf.mode, c.smartsheet.mode, c.graph.mode) == ("mock", "mock", "mock")
    assert all(".mock.invalid" in u for u in (c.sf.api_base_url, c.smartsheet.api_base_url, c.graph.api_base_url, c.graph.login_base_url))


def test_live_variables_without_live_mode_are_ignored():
    env = {k: v for k, v in SF_LIVE.items() if k != "SF_MODE"} | {"SMARTSHEET_ACCESS_TOKEN": "t", "SMARTSHEET_SHEET_ID": "1"}
    c = config.load(env)
    assert c.sf.mode == "mock" and c.sf.api_base_url == config.SF_MOCK_BASE
    assert c.smartsheet.mode == "mock" and c.smartsheet.access_token == "mock-smartsheet-token"


@pytest.mark.parametrize(
    "missing",
    ["SF_API_BASE_URL", "SF_COMPANY_ID", "SF_CLIENT_ID", "SF_KEYVAULT_KEY_ID", "SF_SAML_CERT_PATH", "SF_SAML_ISSUER", "SF_SAML_AUDIENCE", "SF_PLAN_YEARS", "SF_INITIATIVES_PROPERTY"],
)
def test_live_with_a_missing_variable_fails_and_names_it(missing):
    env = {k: v for k, v in SF_LIVE.items() if k != missing}
    with pytest.raises(ConnectorConfigError) as e:
        config.load(env)
    assert missing in str(e.value)
    assert "client-secretish" not in str(e.value)


def test_live_sf_config_is_complete_and_hides_secrets():
    c = config.load(SF_LIVE).sf
    assert c.live and c.api_base_url == "https://api.example.invalid" and c.saml_audience == "www.successfactors.com"
    assert c.goal_budget_per_min == 45
    assert c.plan_years == {7: 2027, 6: 2026} and c.initiatives_property == "cust_initiatives"
    assert "client-secretish" not in repr(c) and "sf.pem" not in repr(c)


def test_bad_mode_value_is_refused():
    with pytest.raises(ConnectorConfigError):
        config.load({"GRAPH_MODE": "maybe"})


def test_smartsheet_region_maps_to_its_base_url_and_token_is_hidden():
    env = {"SMARTSHEET_MODE": "live", "SMARTSHEET_ACCESS_TOKEN": "tok-123", "SMARTSHEET_SHEET_ID": "42", "SMARTSHEET_REGION": "eu"}
    c = config.load(env).smartsheet
    assert c.api_base_url == "https://api.smartsheet.eu/2.0" and c.sheet_id == "42"
    assert "tok-123" not in repr(c)
    with pytest.raises(ConnectorConfigError):
        config.load(env | {"SMARTSHEET_REGION": "mars"})


def test_graph_live_takes_a_certificate_and_key_and_never_a_client_secret():
    base = {"GRAPH_MODE": "live", "GRAPH_TENANT_ID": "t", "GRAPH_CLIENT_ID": "c", "GRAPH_SITE_HOST": "h", "GRAPH_SITE_PATH": "/s", "GRAPH_ITEM_PATH": "f.xlsx"}
    with pytest.raises(ConnectorConfigError):
        config.load(base)
    with pytest.raises(ConnectorConfigError, match="GRAPH_CLIENT_CERT_PATH, GRAPH_CLIENT_KEY_PATH"):
        config.load(base | {"GRAPH_CLIENT_SECRET": "very-secret"})  # the secret option is gone: it is not read
    with pytest.raises(ConnectorConfigError, match="GRAPH_CLIENT_KEY_PATH"):
        config.load(base | {"GRAPH_CLIENT_CERT_PATH": "/c.pem"})
    c = config.load(base | {"GRAPH_CLIENT_SECRET": "very-secret", "GRAPH_CLIENT_CERT_PATH": "/c.pem", "GRAPH_CLIENT_KEY_PATH": "/k.pem"}).graph
    assert c.live and c.client_secret is None and "very-secret" not in repr(c)


def test_column_maps_merge_overrides_and_reject_junk():
    c = config.load({"SMARTSHEET_COLUMN_MAP": '{"item": "Outcome / Initiative"}'}).smartsheet
    assert c.columns["item"] == "Outcome / Initiative" and c.columns["ref"] == "Ref"
    with pytest.raises(ConnectorConfigError):
        config.load({"SMARTSHEET_COLUMN_MAP": "[1, 2]"})


def test_the_refresh_config_carries_no_successfactors_fields():
    fields = config.RefreshConfig.__dataclass_fields__
    assert set(fields) == {"smartsheet", "graph", "max_age_days"}


def test_live_base_urls_must_be_https():
    with pytest.raises(config.ConnectorConfigError, match="https"):
        config.load_sf(SF_LIVE | {"SF_API_BASE_URL": "http://api.example.invalid"})
    assert config.load_sf(SF_LIVE).api_base_url == "https://api.example.invalid"


def test_the_web_process_never_reads_the_jobs_credentials(tmp_path):
    from app.connectors.registry import Connectors

    # Smartsheet and Graph set live with no credentials at all: the job would refuse to start, the
    # web process only reads their _MODE and trusts nothing but live snapshots for them.
    env = {"SMARTSHEET_MODE": "live", "GRAPH_MODE": "live"}
    c = Connectors.from_env(current_year=2027, env=env, engine=migrated_engine(f"sqlite:///{tmp_path}/c.db"))
    try:
        c.ensure_mock_snapshots()  # writes nothing for a live-configured source
        assert c.snapshot("smartsheet") is None and c.snapshots.read("graph") is None
        status = {s["id"]: s for s in c.status()}
        assert status["smartsheet"]["mode"] == "live" and status["smartsheet"]["lastRefreshed"] is None
        assert status["smartsheet"]["stale"] is True
    finally:
        c.close()
    with pytest.raises(config.ConnectorConfigError):
        config.load_refresh(env)


def test_a_mock_snapshot_is_never_served_as_live(tmp_path):
    from app.connectors.refresh import refresh
    from app.connectors.registry import Connectors

    engine = migrated_engine(f"sqlite:///{tmp_path}/c.db")
    live = Connectors.from_env(current_year=2027, env={"SMARTSHEET_MODE": "live"}, engine=engine)
    refresh(config.mock_refresh({}), live.snapshots, ["smartsheet"])
    mock = Connectors.from_env(current_year=2027, env={}, engine=engine)
    try:
        assert live.snapshot("smartsheet") is None
        assert mock.snapshot("smartsheet")["mode"] == "mock"
    finally:
        live.close()
        mock.close()


def test_values_alaska_owes_change_nothing_in_mock():
    c = config.load_sf({})
    assert c.plan_years == {} and c.initiatives_property is None and c.saml_audience == "www.successfactors.com"


@pytest.mark.parametrize("value", ["2027", "7:2027,6:2027", "7:x", ","])
def test_plan_years_must_be_plan_to_year_pairs(value):
    with pytest.raises(ConnectorConfigError, match="SF_PLAN_YEARS"):
        config.load_sf(SF_LIVE | {"SF_PLAN_YEARS": value})


def test_the_initiatives_property_is_a_property_name_or_none():
    assert config.load_sf(SF_LIVE | {"SF_INITIATIVES_PROPERTY": "None"}).initiatives_property is None
    with pytest.raises(ConnectorConfigError, match="SF_INITIATIVES_PROPERTY"):
        config.load_sf(SF_LIVE | {"SF_INITIATIVES_PROPERTY": "name,desc"})


def test_live_startup_fails_naming_a_missing_alaska_value(tmp_path, monkeypatch):
    from app.web import Settings, create_app
    from fastapi.testclient import TestClient

    for k, v in SF_LIVE.items():
        if k != "SF_PLAN_YEARS":
            monkeypatch.setenv(k, v)
    app = create_app(Settings(db_url=f"sqlite:///{tmp_path}/t.db", dist_dir=None, scripted_delay=False))
    with pytest.raises(ConnectorConfigError, match="SF_PLAN_YEARS"):
        with TestClient(app):
            pass
