"""sf-poc.toml: the values Alaska or Rizing fill in. Names the setting on error, never its value."""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from ..connectors.errors import ConnectorConfigError
from ..connectors.successfactors.ias_exchange import DEFAULT_USER_CLAIM

FLOWS = ("saml-keyvault", "ias")
COMMON = ("token_flow", "sf_api_host", "company_id", "user_id", "test_goal_plan_id", "client_id")
SAML_REQUIRED = ("keyvault_key_id", "cert_path", "saml_issuer", "saml_audience")
IAS_REQUIRED = ("ias_url", "private_key_path", "dependency_name")
KNOWN = {*COMMON, *SAML_REQUIRED, *IAS_REQUIRED, "key_id", "test_goal_state", "user_claim", "goal_plan_ids", "evidence_dir", "login", "probe", "fields", "sensitive"}
HOST = re.compile(r"^[A-Za-z0-9.-]{1,253}$")
DEPENDENCY = re.compile(r"^[A-Za-z0-9._-]{1,100}$")
ENTITY_PATH = re.compile(r"^/odata/v2/[A-Za-z0-9_(){}'=.,$?&%/ :-]{1,300}$")
PROPERTY = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")


@dataclass(frozen=True)
class LoginConfig:
    # A separate public IAS test application (PKCE only), or None to log in through the main client
    # (confidential: the code is redeemed with the same private-key JWT).
    client_id: str | None = field(default=None, repr=False)
    port: int = 8765
    scope: str = "openid"


@dataclass(frozen=True)
class ProbeConfig:
    path: str  # an OData path the user's role should not be able to read from, e.g. /odata/v2/User('{user_id}')
    field: str  # the field to $select


@dataclass(frozen=True)
class SensitiveItem:
    """One entity or field CON23 says must not come back. Only whether it does is ever recorded."""

    label: str
    path: str  # an /odata/v2/ path, may carry a query and {user_id}
    field: str  # the property to $select


@dataclass(frozen=True)
class FieldNames:
    """The Goal_ property names behind LLD-05's `goal_description` (500) and `measure_of_success` (1,000)."""

    goal_description: str = "name"
    measure_of_success: str = "metric"


@dataclass(frozen=True)
class PocConfig:
    token_flow: str  # saml-keyvault | ias: REQUIRED, no default
    sf_api_host: str
    company_id: str
    user_id: str  # the named test user's SuccessFactors user id: the ONLY identity sf:poc acts as under saml-keyvault
    test_goal_plan_id: int  # the one plan every write goes to
    client_id: str = field(repr=False)  # saml-keyvault: the SuccessFactors OAuth API key. ias: the IAS client id.
    # saml-keyvault only
    keyvault_key_id: str | None = None
    cert_path: Path | None = None
    saml_issuer: str | None = None
    saml_audience: str | None = None
    # ias only
    ias_url: str | None = None
    private_key_path: Path | None = field(default=None, repr=False)
    dependency_name: str | None = None
    key_id: str | None = None
    user_claim: str = DEFAULT_USER_CLAIM  # the claim that names the SuccessFactors user in the IAS tokens (to confirm)
    login: LoginConfig = LoginConfig()
    goal_plan_ids: tuple[int, ...] = ()  # plans the read commands look in (default: test_goal_plan_id)
    test_goal_state: str = "On Track"
    evidence_dir: Path = Path("evidence/sf-poc")
    probe: ProbeConfig | None = None
    fields: FieldNames = FieldNames()
    sensitive: tuple[SensitiveItem, ...] = ()

    @property
    def sf_base_url(self) -> str:
        return f"https://{self.sf_api_host}"

    @property
    def plans(self) -> tuple[int, ...]:
        return self.goal_plan_ids or (self.test_goal_plan_id,)


def _https_url(value: str, name: str) -> str:
    u = urlsplit(value.strip())
    if u.scheme != "https" or not u.hostname or u.path not in ("", "/") or u.query or u.fragment or u.username:
        raise ConnectorConfigError(f"{name} must be a plain https://<host> URL.")
    return f"{u.scheme}://{u.netloc}"


def load(path: Path) -> PocConfig:
    """Reads the TOML file. Relative paths start at the config file's folder (the evidence folder: at the folder you run from)."""
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except OSError as e:
        raise ConnectorConfigError(f"{path} can't be read. Copy sf-poc.example.toml to sf-poc.toml and fill it in.") from e
    except tomllib.TOMLDecodeError as e:
        raise ConnectorConfigError(f"{path} isn't valid TOML ({e}).") from e
    unknown = sorted(set(raw) - KNOWN)
    if unknown:
        raise ConnectorConfigError(f"{path} has unknown settings: {', '.join(unknown)}.")
    flow = raw.get("token_flow")
    if flow not in FLOWS:
        raise ConnectorConfigError(f"token_flow is required and has no default: set it to {' or '.join(FLOWS)}.")
    required = [*COMMON, *(SAML_REQUIRED if flow == "saml-keyvault" else IAS_REQUIRED)]
    missing = [n for n in required if raw.get(n) in (None, "", 0)]
    if missing:
        raise ConnectorConfigError(f"{path} is missing: {', '.join(missing)}.")
    for name in required:
        if name != "test_goal_plan_id" and not isinstance(raw[name], str):
            raise ConnectorConfigError(f"{name} must be a string.")
    plan_ok = lambda v: isinstance(v, int) and not isinstance(v, bool) and v > 0  # noqa: E731
    if not plan_ok(raw["test_goal_plan_id"]):
        raise ConnectorConfigError("test_goal_plan_id must be a goal plan id (a positive number).")
    plans = raw.get("goal_plan_ids", [])
    if not isinstance(plans, list) or not all(plan_ok(p) for p in plans):
        raise ConnectorConfigError("goal_plan_ids must be a list of goal plan ids.")
    host = raw["sf_api_host"].strip().removeprefix("https://").rstrip("/")
    if not HOST.match(host):
        raise ConnectorConfigError("sf_api_host must be a host name such as api41preview.sapsf.com.")
    here = path.resolve().parent
    rel = lambda p: (here / Path(p.strip()).expanduser()) if not Path(p.strip()).expanduser().is_absolute() else Path(p.strip()).expanduser()  # noqa: E731
    extra: dict = {}
    if flow == "saml-keyvault":
        if not re.fullmatch(r"https://[A-Za-z0-9.-]+/keys/[A-Za-z0-9-]+/[A-Za-z0-9]+", raw["keyvault_key_id"].strip()):
            raise ConnectorConfigError("keyvault_key_id must be https://<vault>/keys/<name>/<version>.")
        extra = dict(keyvault_key_id=raw["keyvault_key_id"].strip(), cert_path=rel(raw["cert_path"]), saml_issuer=raw["saml_issuer"].strip(), saml_audience=raw["saml_audience"].strip())
    else:
        if not DEPENDENCY.match(raw["dependency_name"].strip()):
            raise ConnectorConfigError("dependency_name must be the SuccessFactors dependency's name in IAS (letters, digits, . _ -).")
        extra = dict(ias_url=_https_url(raw["ias_url"], "ias_url"), private_key_path=rel(raw["private_key_path"]), dependency_name=raw["dependency_name"].strip(), key_id=(raw.get("key_id") or "").strip() or None)
    login_raw = raw.get("login", {})
    if not isinstance(login_raw, dict) or set(login_raw) - {"client_id", "port", "scope"}:
        raise ConnectorConfigError("[login] takes client_id, port and scope only.")
    port = login_raw.get("port", 8765)
    if isinstance(port, bool) or not isinstance(port, int) or not 1024 <= port <= 65535:
        raise ConnectorConfigError("[login] port must be a number between 1024 and 65535.")
    login = LoginConfig(client_id=(login_raw.get("client_id") or "").strip() or None, port=port, scope=str(login_raw.get("scope", "openid")).strip() or "openid")
    probe_raw = raw.get("probe")
    probe = None
    if probe_raw is not None:
        if not isinstance(probe_raw, dict) or set(probe_raw) != {"path", "field"} or not all(isinstance(v, str) and v.strip() for v in probe_raw.values()):
            raise ConnectorConfigError("[probe] needs path and field, both strings.")
        if not probe_raw["path"].startswith("/odata/v2/") or not PROPERTY.fullmatch(probe_raw["field"]):
            raise ConnectorConfigError("[probe] path must start with /odata/v2/ and field must be one property name.")
        probe = ProbeConfig(probe_raw["path"].strip(), probe_raw["field"])
    fields_raw = raw.get("fields", {})
    if not isinstance(fields_raw, dict) or set(fields_raw) - {"goal_description", "measure_of_success"} or not all(isinstance(v, str) and PROPERTY.fullmatch(v) for v in fields_raw.values()):
        raise ConnectorConfigError("[fields] takes goal_description and measure_of_success, each one property name.")
    sensitive = []
    for item in raw.get("sensitive", []):
        if not isinstance(item, dict) or set(item) != {"label", "path", "field"} or not all(isinstance(v, str) and v.strip() for v in item.values()):
            raise ConnectorConfigError("each [[sensitive]] needs label, path and field, all strings.")
        if not ENTITY_PATH.match(item["path"]) or not PROPERTY.fullmatch(item["field"]):
            raise ConnectorConfigError("[[sensitive]] path must start with /odata/v2/ and field must be one property name.")
        sensitive.append(SensitiveItem(item["label"].strip()[:60], item["path"].strip(), item["field"]))
    return PocConfig(
        token_flow=flow,
        sf_api_host=host,
        company_id=raw["company_id"].strip(),
        user_id=raw["user_id"].strip(),
        test_goal_plan_id=raw["test_goal_plan_id"],
        client_id=raw["client_id"].strip(),
        user_claim=str(raw.get("user_claim", DEFAULT_USER_CLAIM)).strip() or DEFAULT_USER_CLAIM,
        login=login,
        goal_plan_ids=tuple(plans),
        test_goal_state=str(raw.get("test_goal_state", "On Track")).strip() or "On Track",
        evidence_dir=Path(str(raw.get("evidence_dir", "evidence/sf-poc")).strip() or "evidence/sf-poc").expanduser(),
        probe=probe,
        fields=FieldNames(**fields_raw),
        sensitive=tuple(sensitive),
        **extra,
    )
