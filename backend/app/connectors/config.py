"""Connector configuration, from the environment. Mock unless told otherwise, and fail closed.

A connector is live only when its `<NAME>_MODE=live` and every required variable is set. Live
variables without `_MODE=live` are ignored, so nothing goes live by accident. `_MODE=live` with a
missing variable stops startup with an error that names the variables, never their values.

Credentials are split by caller (LLD-04): the SuccessFactors signing key belongs to the web
process (it acts as the signed-in person); the Smartsheet token and Graph credential belong to
the refresh job (no person). `RefreshConfig` has no SuccessFactors fields on purpose (CON18).
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from ..secret_files import SecretConfigError, read_secret
from .errors import ConnectorConfigError

REPO = Path(__file__).resolve().parents[3]

MOCK, LIVE = "mock", "live"

# Mock endpoints use the reserved .invalid TLD: if a mock request ever reached a real transport,
# DNS would fail rather than contact anyone.
SF_MOCK_BASE = "https://api-sf.mock.invalid"
SMARTSHEET_MOCK_BASE = "https://api.smartsheet.mock.invalid/2.0"
GRAPH_MOCK_BASE = "https://graph.mock.invalid/v1.0"
GRAPH_MOCK_LOGIN = "https://login.mock.invalid"
GRAPH_LIVE_BASE = "https://graph.microsoft.com/v1.0"
GRAPH_LIVE_LOGIN = "https://login.microsoftonline.com"

SMARTSHEET_REGIONS = {
    "us": "https://api.smartsheet.com/2.0",
    "eu": "https://api.smartsheet.eu/2.0",
    "au": "https://api.smartsheet.au/2.0",
    "gov": "https://api.smartsheetgov.com/2.0",
}

# Column titles the mapping expects (role -> title in the sheet or workbook). Assumed until Alaska
# names the real columns; override with SMARTSHEET_COLUMN_MAP / GRAPH_COLUMN_MAP (JSON).
SMARTSHEET_DEFAULT_COLUMNS = {
    "item": "Item",
    "ref": "Ref",
    "type": "Type",
    "plan_year": "Plan Year",
    "description": "Description",
    "measure": "Measure",
    "division": "Division",
    "accountable_role": "Accountable Role",
    "status": "Status",
    "quarter": "Quarter",
    "finish": "Finish",
}
GRAPH_DEFAULT_COLUMNS = {
    "level": "Level",
    "division": "Division",
    "team": "Team",
    "plan_year": "Plan Year",
    "title": "Goal",
    "description": "Description",
    "initiative": "Initiative",
    "enterprise_outcome": "Enterprise Outcome",
    "last_reviewed": "Last Reviewed",
}


def mode_of(env: Mapping[str, str], name: str) -> str:
    """A connector's configured mode from `<NAME>_MODE` alone; reads no credential."""
    return _mode(env, name)


def _https(env: Mapping[str, str], name: str) -> str:
    value = env[name].strip().rstrip("/")
    if not value.lower().startswith("https://"):
        raise ConnectorConfigError(f"{name} must be an https:// URL.")
    return value


def _mode(env: Mapping[str, str], name: str) -> str:
    value = (env.get(f"{name}_MODE") or MOCK).strip().lower()
    if value not in (MOCK, LIVE):
        raise ConnectorConfigError(f"{name}_MODE must be 'mock' or 'live'.")
    return value


def _require(env: Mapping[str, str], names: list[str], connector: str) -> None:
    missing = [n for n in names if not (env.get(n) or "").strip()]
    if missing:
        raise ConnectorConfigError(f"{connector} is set to live but these variables are missing: {', '.join(missing)}.")


def _float(env: Mapping[str, str], name: str, default: float) -> float:
    raw = env.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        return float(raw)
    except ValueError as e:
        raise ConnectorConfigError(f"{name} must be a number.") from e


def _column_map(env: Mapping[str, str], name: str, default: dict[str, str]) -> dict[str, str]:
    raw = env.get(name)
    if not raw:
        return dict(default)
    try:
        override = json.loads(raw)
    except ValueError as e:
        raise ConnectorConfigError(f"{name} must be a JSON object of role to column title.") from e
    if not isinstance(override, dict) or not all(isinstance(v, str) for v in override.values()):
        raise ConnectorConfigError(f"{name} must be a JSON object of role to column title.")
    return {**default, **override}


@dataclass(frozen=True)
class SfConfig:
    mode: str
    api_base_url: str
    company_id: str
    client_id: str = field(repr=False)
    saml_issuer: str
    saml_audience: str
    cert_path: Path | None
    goal_plan_ids: tuple[int, ...]
    timeout_s: float
    # Local guard under the tenant-wide 50/min Goal_ budget (live only; the mock has no budget).
    goal_budget_per_min: int | None
    # Goal plan id -> the plan year it is (SF_PLAN_YEARS). Plans aren't calendar years (the 2027
    # plan opens in September 2026), so live never guesses the year from dates. Empty in mock:
    # the year is then the plan's due year, which fits the mock's plans.
    plan_years: dict[int, int] = field(default_factory=dict)
    # The Goal_ property that holds Initiatives (SF_INITIATIVES_PROPERTY), or None when there is
    # none (mock, or live set to "none"). SAP's guide documents no such property.
    initiatives_property: str | None = None
    # The User properties that hold the job code (SF_USER_JOB_CODE_PROPERTY, default jobCode) and the
    # career step (SF_USER_CAREER_STEP_PROPERTY, default none = not requested). Both are read for the
    # role card only and never reach the model. To confirm with Alaska.
    user_job_code_property: str = "jobCode"
    user_career_step_property: str | None = None
    # EXISTING_GOALS_FIELDS: what text of a current-year goal may reach the model. Default ("name",): the Goal
    # Description only. ("name", "metric") adds the Measure of Success, only once Alaska confirms the field isn't
    # used for progress notes or manager remarks (CON23). Fail closed: anything else is a config error.
    existing_goals_fields: tuple[str, ...] = ("name",)
    # SF_TOKEN_FLOW: how a live token is got (ias | saml-keyvault). REQUIRED in live mode, no default (the choice
    # is Alaska's and the team's, per environment). Mock mode ignores it: "mock" when unset.
    token_flow: str = "mock"
    # saml-keyvault only: the Key Vault key's full id, https://<vault>/keys/<name>/<version>.
    keyvault_key_id: str | None = None
    # ias only (Track 1): the IAS tenant, the app's IAS client, its private-key JWT key (a file path),
    # the SuccessFactors dependency's name in IAS and the key's `kid`, if it has one. A private key,
    # never a client secret: web workload identity only (CON18).
    ias_url: str | None = None
    ias_client_id: str | None = field(default=None, repr=False)
    ias_private_key_path: Path | None = field(default=None, repr=False)
    ias_dependency_name: str | None = None
    ias_key_id: str | None = None
    ias_user_claim: str = "login_name"  # the claim that names the SuccessFactors user (SF_IAS_USER_CLAIM; to confirm)

    @property
    def live(self) -> bool:
        return self.mode == LIVE


@dataclass(frozen=True)
class SmartsheetConfig:
    mode: str
    api_base_url: str
    access_token: str = field(repr=False)
    sheet_id: str
    columns: dict[str, str]
    timeout_s: float

    @property
    def live(self) -> bool:
        return self.mode == LIVE


@dataclass(frozen=True)
class GraphConfig:
    mode: str
    api_base_url: str
    login_base_url: str
    tenant_id: str
    client_id: str = field(repr=False)
    client_secret: str | None = field(repr=False)  # the mock only: live uses the certificate
    cert_path: Path | None
    key_path: Path | None = field(repr=False)
    site_host: str
    site_path: str
    item_path: str
    sheet_name: str | None
    columns: dict[str, str]
    timeout_s: float

    @property
    def live(self) -> bool:
        return self.mode == LIVE


@dataclass(frozen=True)
class RefreshConfig:
    """What the refresh job may hold: Smartsheet and Graph only. No SuccessFactors (CON18).
    A connector the job wasn't asked to refresh is None, so its variables are never read."""

    smartsheet: SmartsheetConfig | None
    graph: GraphConfig | None
    max_age_days: int


@dataclass(frozen=True)
class ConnectorConfigs:
    sf: SfConfig
    refresh: RefreshConfig

    @property
    def smartsheet(self) -> SmartsheetConfig:
        assert self.refresh.smartsheet is not None
        return self.refresh.smartsheet

    @property
    def graph(self) -> GraphConfig:
        assert self.refresh.graph is not None
        return self.refresh.graph


def load_sf(env: Mapping[str, str]) -> SfConfig:
    mode = _mode(env, "SF")
    flow = (env.get("SF_TOKEN_FLOW") or "").strip()
    if flow not in ("", "ias", "saml-keyvault"):
        raise ConnectorConfigError("SF_TOKEN_FLOW must be ias or saml-keyvault.")
    if not flow and mode == LIVE:
        raise ConnectorConfigError("SuccessFactors is set to live but SF_TOKEN_FLOW is not set. It has no default: set it to saml-keyvault or ias for this environment.")
    flow = flow or "mock"
    if mode == MOCK:
        return SfConfig(
            mode=MOCK,
            api_base_url=SF_MOCK_BASE,
            company_id="MOCKCO",
            client_id="mock-api-key",
            saml_issuer="goal-coach-mock",
            saml_audience="www.successfactors.com",
            cert_path=None,
            goal_plan_ids=(),
            timeout_s=_float(env, "SF_TIMEOUT_S", 20.0),
            goal_budget_per_min=None,
            user_career_step_property="careerStep",  # the mock users carry it (personas.yaml)
            existing_goals_fields=_existing_goals_fields(env.get("EXISTING_GOALS_FIELDS")),
        )
    # The last four are values only Alaska can give (backend/README.md, "Values needed from Alaska").
    common = ["SF_API_BASE_URL", "SF_COMPANY_ID", "SF_PLAN_YEARS", "SF_INITIATIVES_PROPERTY"]
    saml = ["SF_CLIENT_ID", "SF_SAML_CERT_PATH", "SF_SAML_ISSUER", "SF_SAML_AUDIENCE"]
    ias = ["SF_IAS_URL", "SF_IAS_CLIENT_ID", "SF_IAS_PRIVATE_KEY_PATH", "SF_IAS_DEPENDENCY_NAME"]
    _require(env, [*common, *ias] if flow == "ias" else [*common, *saml, "SF_KEYVAULT_KEY_ID"], "SuccessFactors")
    is_ias = flow == "ias"
    plan_ids_raw = (env.get("SF_GOAL_PLAN_IDS") or "").strip()
    try:
        plan_ids = tuple(int(x) for x in plan_ids_raw.split(",") if x.strip())
    except ValueError as e:
        raise ConnectorConfigError("SF_GOAL_PLAN_IDS must be a comma-separated list of plan ids.") from e
    return SfConfig(
        mode=LIVE,
        api_base_url=_https(env, "SF_API_BASE_URL"),
        company_id=env["SF_COMPANY_ID"].strip(),
        client_id="" if is_ias else env["SF_CLIENT_ID"].strip(),
        saml_issuer="" if is_ias else env["SF_SAML_ISSUER"].strip(),
        saml_audience="" if is_ias else env["SF_SAML_AUDIENCE"].strip(),
        cert_path=None if is_ias else Path(env["SF_SAML_CERT_PATH"].strip()),
        goal_plan_ids=plan_ids,
        timeout_s=_float(env, "SF_TIMEOUT_S", 20.0),
        goal_budget_per_min=int(_float(env, "SF_GOAL_BUDGET_PER_MIN", 45)),
        plan_years=_plan_years(env["SF_PLAN_YEARS"]),
        initiatives_property=_initiatives_property(env["SF_INITIATIVES_PROPERTY"]),
        user_job_code_property=_user_property(env.get("SF_USER_JOB_CODE_PROPERTY"), "SF_USER_JOB_CODE_PROPERTY") or "jobCode",
        user_career_step_property=_user_property(env.get("SF_USER_CAREER_STEP_PROPERTY"), "SF_USER_CAREER_STEP_PROPERTY"),
        existing_goals_fields=_existing_goals_fields(env.get("EXISTING_GOALS_FIELDS")),
        token_flow=flow,
        keyvault_key_id=None if is_ias else env["SF_KEYVAULT_KEY_ID"].strip(),
        ias_url=_https(env, "SF_IAS_URL") if is_ias else None,
        ias_client_id=env["SF_IAS_CLIENT_ID"].strip() if is_ias else None,
        ias_private_key_path=Path(env["SF_IAS_PRIVATE_KEY_PATH"].strip()) if is_ias else None,
        ias_dependency_name=_dependency_name(env["SF_IAS_DEPENDENCY_NAME"]) if is_ias else None,
        ias_key_id=(env.get("SF_IAS_KEY_ID") or "").strip() or None if is_ias else None,
        ias_user_claim=_user_claim(env.get("SF_IAS_USER_CLAIM")) if is_ias else "login_name",
    )


def _user_claim(raw: str | None) -> str:
    value = (raw or "").strip() or "login_name"
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.:-]{0,63}", value):
        raise ConnectorConfigError("SF_IAS_USER_CLAIM must be a claim name.")
    return value


def _dependency_name(raw: str) -> str:
    value = raw.strip()
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,100}", value):
        raise ConnectorConfigError("SF_IAS_DEPENDENCY_NAME must be the SuccessFactors dependency's name in IAS (letters, digits, . _ -).")
    return value


def _plan_years(raw: str) -> dict[int, int]:
    """"7:2027,6:2026" -> {7: 2027, 6: 2026}."""
    try:
        pairs = [part.split(":") for part in raw.split(",") if part.strip()]
        out = {int(plan): int(year) for plan, year in pairs}
    except ValueError:
        out = {}
    if not out or len(set(out.values())) != len(out):
        raise ConnectorConfigError("SF_PLAN_YEARS must be goal plan id:plan year pairs, one plan per year, e.g. 7:2027,6:2026.")
    return out


def _initiatives_property(raw: str) -> str | None:
    value = raw.strip()
    if value.lower() == "none":
        return None
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,63}", value):
        raise ConnectorConfigError("SF_INITIATIVES_PROPERTY must be a Goal_ property name, or none.")
    return value


def _existing_goals_fields(raw: str | None) -> tuple[str, ...]:
    value = ",".join(p.strip().lower() for p in (raw or "").split(",") if p.strip()) or "name"
    if value not in ("name", "name,metric"):
        raise ConnectorConfigError("EXISTING_GOALS_FIELDS must be name or name,metric.")
    return tuple(value.split(","))


def _user_property(raw: str | None, var: str) -> str | None:
    value = (raw or "").strip()
    if not value or value.lower() == "none":
        return None
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,63}", value):
        raise ConnectorConfigError(f"{var} must be a User property name, or none.")
    return value


def load_smartsheet(env: Mapping[str, str]) -> SmartsheetConfig:
    mode = _mode(env, "SMARTSHEET")
    columns = _column_map(env, "SMARTSHEET_COLUMN_MAP", SMARTSHEET_DEFAULT_COLUMNS)
    timeout = _float(env, "SMARTSHEET_TIMEOUT_S", 30.0)
    if mode == MOCK:
        return SmartsheetConfig(MOCK, SMARTSHEET_MOCK_BASE, "mock-smartsheet-token", "4583173393803140", columns, timeout)
    try:
        token = read_secret(env, "SMARTSHEET_ACCESS_TOKEN")
    except SecretConfigError as e:
        raise ConnectorConfigError(str(e)) from None
    missing = ["SMARTSHEET_ACCESS_TOKEN_FILE"] if not token else []
    missing += [n for n in ["SMARTSHEET_SHEET_ID"] if not (env.get(n) or "").strip()]
    if missing:
        raise ConnectorConfigError(f"Smartsheet is set to live but these variables are missing: {', '.join(missing)}.")
    region = (env.get("SMARTSHEET_REGION") or "us").strip().lower()
    if region not in SMARTSHEET_REGIONS:
        raise ConnectorConfigError(f"SMARTSHEET_REGION must be one of {', '.join(SMARTSHEET_REGIONS)}.")
    return SmartsheetConfig(LIVE, SMARTSHEET_REGIONS[region], token, env["SMARTSHEET_SHEET_ID"].strip(), columns, timeout)


def load_graph(env: Mapping[str, str]) -> GraphConfig:
    mode = _mode(env, "GRAPH")
    columns = _column_map(env, "GRAPH_COLUMN_MAP", GRAPH_DEFAULT_COLUMNS)
    timeout = _float(env, "GRAPH_TIMEOUT_S", 30.0)
    if mode == MOCK:
        return GraphConfig(
            mode=MOCK,
            api_base_url=GRAPH_MOCK_BASE,
            login_base_url=GRAPH_MOCK_LOGIN,
            tenant_id="00000000-0000-4000-8000-00000000mock",
            client_id="mock-client-id",
            client_secret="mock-client-secret",
            cert_path=None,
            key_path=None,
            site_host="example.sharepoint.com",
            site_path="/sites/mock-strategy",
            item_path="Team Goals/2027 Division and Team Goals.xlsx",
            sheet_name=None,
            columns=columns,
            timeout_s=timeout,
        )
    _require(env, ["GRAPH_TENANT_ID", "GRAPH_CLIENT_ID", "GRAPH_SITE_HOST", "GRAPH_SITE_PATH", "GRAPH_ITEM_PATH"], "Microsoft Graph")
    # A certificate and its key, both files. There is no client-secret option (GRAPH_CLIENT_SECRET is not read).
    _require(env, ["GRAPH_CLIENT_CERT_PATH", "GRAPH_CLIENT_KEY_PATH"], "Microsoft Graph")
    cert = env["GRAPH_CLIENT_CERT_PATH"].strip()
    key = env["GRAPH_CLIENT_KEY_PATH"].strip()
    return GraphConfig(
        mode=LIVE,
        api_base_url=GRAPH_LIVE_BASE,
        login_base_url=GRAPH_LIVE_LOGIN,
        tenant_id=env["GRAPH_TENANT_ID"].strip(),
        client_id=env["GRAPH_CLIENT_ID"].strip(),
        client_secret=None,  # the mock only
        cert_path=Path(cert),
        key_path=Path(key),
        site_host=env["GRAPH_SITE_HOST"].strip(),
        site_path=env["GRAPH_SITE_PATH"].strip(),
        item_path=env["GRAPH_ITEM_PATH"].strip(),
        sheet_name=(env.get("GRAPH_SHEET_NAME") or "").strip() or None,
        columns=columns,
        timeout_s=timeout,
    )


REFRESH_NAMES = ("smartsheet", "graph")


def snapshot_max_age_days(env: Mapping[str, str] | None = None) -> int:
    """When a snapshot counts as out of date. Shared by the job and the web. (The snapshots themselves are
    in the database, table connector_snapshot.)"""
    env = os.environ if env is None else env
    return int(_float(env, "CONNECTORS_MAX_AGE_DAYS", 35))


def load_refresh(env: Mapping[str, str] | None = None, names: tuple[str, ...] | list[str] = REFRESH_NAMES) -> RefreshConfig:
    """The job's configuration. Reads only the named connectors' variables."""
    env = os.environ if env is None else env
    max_age = snapshot_max_age_days(env)
    return RefreshConfig(
        smartsheet=load_smartsheet(env) if "smartsheet" in names else None,
        graph=load_graph(env) if "graph" in names else None,
        max_age_days=max_age,
    )


def mock_refresh(env: Mapping[str, str] | None = None) -> RefreshConfig:
    """Mock Smartsheet and Graph whatever the environment says. The web process uses this to seed
    missing mock snapshots without ever reading the job's credentials."""
    return RefreshConfig(load_smartsheet({}), load_graph({}), snapshot_max_age_days(env))


def load(env: Mapping[str, str] | None = None) -> ConnectorConfigs:
    env = os.environ if env is None else env
    return ConnectorConfigs(sf=load_sf(env), refresh=load_refresh(env))
