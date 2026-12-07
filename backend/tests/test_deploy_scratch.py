"""CON18 / G-10 in the deployment shape (deploy/scratch/): only goals-web may sign. Static checks over the Kubernetes
templates and the Terraform, so an edit that hands the signing credential to a CronJob fails in CI, long before
anyone applies it. The live proof is the probe Jobs (deploy/scratch/k8s/probe-jobs.yaml); this is the guard rail."""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path

import pytest
import yaml

from app.connectors.con18 import CREDENTIAL_ENV

REPO = Path(__file__).resolve().parents[2]
SCRATCH = REPO / "deploy" / "scratch"
TERRAFORM = SCRATCH / "terraform"
CRON_ACCOUNTS = {"goals-refresh", "goals-nudge"}
DUMMY = {
    "NAMESPACE": "goals",
    "APP_IMAGE": "acr.example/goal-coach:t",
    "PROBE_IMAGE": "acr.example/goals-infra-probe:t",
    "CLIENT_ID_WEB": "00000000-0000-0000-0000-00000000000a",
    "CLIENT_ID_REFRESH": "00000000-0000-0000-0000-00000000000b",
    "CLIENT_ID_NUDGE": "00000000-0000-0000-0000-00000000000c",
    "CLIENT_ID_MIGRATE": "00000000-0000-0000-0000-00000000000d",
    "SF_KEY_ID": "https://kv.example.vault.azure.net/keys/sf-saml-signing/v1",
    "SQL_SERVER": "sql.example.database.windows.net",
    "SQL_DATABASE": "goalcoach",
}


@pytest.fixture(scope="module")
def docs(tmp_path_factory) -> list[dict]:
    spec = importlib.util.spec_from_file_location("scratch_render", SCRATCH / "render.py")
    assert spec and spec.loader
    render = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(render)
    out = tmp_path_factory.mktemp("k8s")
    files = render.render(DUMMY, out)  # strict: fails if any template has a placeholder without a value
    loaded = [d for f in files for d in yaml.safe_load_all(f.read_text()) if d]
    assert loaded
    return loaded


def pod_spec(doc: dict) -> dict | None:
    kind = doc["kind"]
    if kind == "Deployment":
        return doc["spec"]["template"]
    if kind == "Job":
        return doc["spec"]["template"]
    if kind == "CronJob":
        return doc["spec"]["jobTemplate"]["spec"]["template"]
    return None


def workloads(docs: list[dict]) -> list[tuple[dict, dict]]:
    return [(d, t) for d in docs if (t := pod_spec(d)) is not None]


def env_names(template: dict) -> set[str]:
    return {e["name"] for c in template["spec"]["containers"] for e in c.get("env", [])}


def test_only_goals_web_carries_a_successfactors_credential_setting(docs):
    for doc, tpl in workloads(docs):
        account = tpl["spec"]["serviceAccountName"]
        carries = env_names(tpl) & set(CREDENTIAL_ENV)
        if account != "goals-web" or doc["kind"] == "CronJob":
            assert not carries, f"{doc['kind']} {doc['metadata']['name']} ({account}) must not carry {carries} (CON18)"
    web = [d for d in docs if d["kind"] == "Deployment" and d["metadata"]["name"] == "goals-web"]
    assert len(web) == 1 and "SF_KEYVAULT_KEY_ID" in env_names(pod_spec(web[0]))


def test_cronjobs_never_run_as_goals_web(docs):
    crons = [(d, t) for d, t in workloads(docs) if d["kind"] == "CronJob"]
    assert {d["metadata"]["name"] for d, _ in crons} == CRON_ACCOUNTS
    for doc, tpl in crons:
        assert tpl["spec"]["serviceAccountName"] == doc["metadata"]["name"]
        assert doc["spec"]["concurrencyPolicy"] == "Forbid"


def test_every_service_account_has_its_own_identity(docs):
    sas = {d["metadata"]["name"]: d for d in docs if d["kind"] == "ServiceAccount"}
    assert set(sas) == {"goals-web", "goals-migrate"} | CRON_ACCOUNTS
    ids = [sa["metadata"]["annotations"]["azure.workload.identity/client-id"] for sa in sas.values()]
    assert len(set(ids)) == 4, "each workload must map to a DIFFERENT Azure identity"
    assert all(sa["automountServiceAccountToken"] is False for sa in sas.values())


def test_probe_expectations_match_the_split(docs):
    probes = {}
    for doc, tpl in workloads(docs):
        if doc["kind"] == "Job":
            probes[tpl["spec"]["serviceAccountName"]] = {e["name"]: e["value"] for c in tpl["spec"]["containers"] for e in c["env"]}
    assert probes["goals-web"]["PROBE_EXPECT_SIGN"] == "allowed"
    assert all(probes[a]["PROBE_EXPECT_SIGN"] == "denied" for a in CRON_ACCOUNTS)
    assert probes["goals-nudge"]["PROBE_EXPECT_WRITE"] == "no"


def test_pods_are_locked_down(docs):
    for doc, tpl in workloads(docs):
        spec, name = tpl["spec"], doc["metadata"]["name"]
        assert tpl["metadata"]["labels"]["azure.workload.identity/use"] == "true", name
        assert spec["automountServiceAccountToken"] is False, name
        assert spec["securityContext"]["runAsNonRoot"] is True, name
        for c in spec["containers"]:
            sc = c["securityContext"]
            assert sc["readOnlyRootFilesystem"] is True and sc["allowPrivilegeEscalation"] is False, name
            assert sc["capabilities"]["drop"] == ["ALL"], name


def test_nothing_is_exposed_outside_the_cluster(docs):
    for d in docs:
        if d["kind"] == "Service":
            assert d["spec"]["type"] == "ClusterIP"
        assert d["kind"] != "Ingress"


def role_assignments() -> dict[str, str]:
    """Every azurerm_role_assignment in the stack, by resource name -> body."""
    out: dict[str, str] = {}
    for p in sorted(TERRAFORM.glob("*.tf")):
        out |= dict(re.findall(r'resource "azurerm_role_assignment" "(\w+)" \{(.*?)\n\}', p.read_text(), flags=re.S))
    return out


def test_terraform_never_uses_a_secrets_role_for_the_signing_key():
    roles = [m for body in role_assignments().values() for m in re.findall(r'role_definition_name\s*=\s*(.*)', body)]
    assert roles and not [r for r in roles if "Secrets" in r]


def test_terraform_gives_only_goals_web_a_role_on_the_key():
    assignments = role_assignments()
    # Which workload identity each assignment is for, across EVERY Terraform file: only one, goals-web.
    to_workloads = {n: re.findall(r'azurerm_user_assigned_identity\.wl\["(\w+)"\]', b) for n, b in assignments.items()}
    assert {n: w for n, w in to_workloads.items() if w} == {"web_sign": ["web"]}
    assert "azurerm_key_vault_key.sf_signing.resource_versionless_id" in assignments["web_sign"], "scope the role to the one key"


def test_signing_key_can_only_sign():
    text = (TERRAFORM / "keyvault.tf").read_text()
    assert re.search(r'key_opts\s*=\s*\["sign", "verify"\]', text)


def test_dockerignore_keeps_local_secrets_out_of_the_image():
    lines = set((REPO / ".dockerignore").read_text().split())
    assert {"**/.env", "**/*.env", "**/*.pem", "data", "secrets", "var"} <= lines


# -- the database: Entra-only login, a migration identity with the only DDL rights, an append-only audit table ---------------------------


def db_roles() -> dict[str, list[str]]:
    """The roles per workload from sql.tf's `db_roles` map: {"web": [...], ...}."""
    text = (TERRAFORM / "sql.tf").read_text()
    block = re.search(r"db_roles = \{(.*?)\n  \}", text, flags=re.S).group(1)
    return {k: re.findall(r'"(\w+)"', v) for k, v in re.findall(r"(\w+)\s*=\s*\[(.*?)\]", block)}


def test_only_the_migration_identity_has_ddl_rights_and_the_app_identities_read_and_write(tmp_path):
    roles = db_roles()
    assert set(roles) == {"web", "refresh", "nudge", "migrate"}
    assert {k for k, r in roles.items() if {"db_ddladmin", "db_owner", "db_securityadmin"} & set(r)} == {"migrate"}
    assert set(roles["web"]) == set(roles["refresh"]) == {"db_datareader", "db_datawriter"}
    assert roles["nudge"] == ["db_datareader"]
    assert "ddladmin" in "".join(roles["migrate"])


def test_the_app_identities_are_denied_update_and_delete_on_the_audit_table():
    text = (TERRAFORM / "sql.tf").read_text()
    assert re.search(r'audit_deny_users\s*=\s*\["web", "refresh", "nudge"\]', text)
    assert "DENY UPDATE, DELETE ON OBJECT::dbo.audit_events" in text
    assert "migrate" not in re.search(r"audit_deny_users\s*=\s*\[(.*?)\]", text).group(1)
    assert 'output "db_post_migration_sql"' in (TERRAFORM / "outputs.tf").read_text()


def test_the_sql_server_is_entra_only():
    assert "azuread_authentication_only = true" in (TERRAFORM / "sql.tf").read_text()


def test_the_migration_job_runs_the_migration_as_its_own_identity_before_anything_else_needs_it(docs):
    (job,) = [d for d in docs if d["kind"] == "Job" and d["metadata"]["name"] == "goals-migrate"]
    tpl = pod_spec(job)
    assert tpl["spec"]["serviceAccountName"] == "goals-migrate" and tpl["spec"]["restartPolicy"] == "Never"
    (container,) = tpl["spec"]["containers"]
    assert container["command"] == ["python", "-m", "app.migrate"]
    assert not env_names(tpl) & set(CREDENTIAL_ENV), "the migration Job must carry no SuccessFactors setting"
    # the web pods wait for the schema, with a read-only check, instead of creating it
    (web,) = [d for d in docs if d["kind"] == "Deployment" and d["metadata"]["name"] == "goals-web"]
    (wait,) = pod_spec(web)["spec"]["initContainers"]
    assert "app.migrate check" in wait["command"][-1] and "app.migrate\"" not in wait["command"][-1]


def test_every_workload_logs_in_with_its_own_token_and_no_secret_reaches_the_database_setting(docs):
    for doc, tpl in workloads(docs):
        if doc["metadata"]["name"].startswith("probe-") or doc["metadata"]["name"] == "goals-nudge":
            continue  # the probe has its own, pyodbc-based login (probe.py)
        containers = [*tpl["spec"].get("initContainers", []), *tpl["spec"]["containers"]]
        for c in containers:
            env = {e["name"]: e.get("value") for e in c.get("env", [])}
            assert env.get("GOAL_COACH_DB_AUTH") == "entra", f"{doc['metadata']['name']}/{c['name']}"
            assert env.get("GOAL_COACH_DB_URL_FILE") == "/etc/goals/db-url" and "GOAL_COACH_DB_URL" not in env
    (cm,) = [d for d in docs if d["kind"] == "ConfigMap" and d["metadata"]["name"] == "goals-db"]
    url = cm["data"]["db-url"]
    assert url.startswith("mssql+pyodbc://@sql.example.database.windows.net:1433/goalcoach?")  # no user, no password
    assert "Encrypt=yes" in url and "TrustServerCertificate=no" in url and "PWD" not in url.upper() and "PASSWORD" not in url.upper()
    from sqlalchemy.engine import make_url

    from app.db_auth import check_entra_url

    check_entra_url(make_url(url))  # the app's own check accepts exactly this URL
