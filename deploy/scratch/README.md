# Scratch infrastructure: proving the Goal Coach's identity split in our own Azure subscription

**This is scaffolding, not what ships to Alaska.** Alaska supplies Terraform modules, Jetway scaffolds the repo and
pipeline, and their platform operator turns one microservice YAML into the real cluster resources (ADR-009). Nobody
applies raw manifests there. This folder exists to prove, somewhere we control, the parts that carry over whatever
wraps them. Read Alaska's SDP/Jetway docs before building anything for their environment.

## Known gap: state after the Entra SQL work (PRs #12–#14, then `port-sql-entra`)

Read this before deploying anything here. After #13 the app no longer started on these manifests as they stood (decided and accepted on
2026-12-03). The `port-sql-entra` work closes most of it in code and manifests; **none of it has been applied to the scratch subscription.**
`ENTRA-SQL-RUNBOOK.md` is how to prove it, step by step, with PASS/STOP criteria.

**Closed in code and manifests (unproven until the runbook runs)**

1. *The app exits on an unmigrated database.* Schema changes are now a **migration Job** (`k8s/35-goals-migrate.yaml`, `python -m app.migrate`) that runs
   before the workloads, as its own identity, `goals-migrate`, with DDL rights (`terraform/sql.tf`). `goals-web` has an initContainer that
   waits (read-only) until the schema is current. Apply in the order the runbook gives.
2. *Per-pod SQLite shares nothing.* `25-goals-config.yaml` now points every workload at the scratch **Azure SQL** database, and `goals-web`
   runs two replicas on it, so sessions, snapshots and the refresh Job's writes are shared.
3. *The driver can't log in to Entra-only Azure SQL.* The app now uses pyodbc and ODBC Driver 18 (installed in the image from Microsoft's
   signed apt repo, pinned) and, with `GOAL_COACH_DB_AUTH=entra`, logs in with the workload identity's token (`backend/app/db_auth.py`):
   no password anywhere. The migration and workload identities hold only the roles they need; the app identities are also DENIED
   UPDATE and DELETE on `audit_events` after the migration (`db_post_migration_sql`).

**Still open**

- **Unverified against real Entra.** Azure SQL Edge can't do Entra. The token hook is unit-tested with a fake credential, the Terraform passes
  `terraform validate`, and the manifests pass `kubectl apply --dry-run=client`; the real login, the grants and the denials are what the runbook proves.
- `terraform apply` now adds the `goals-migrate` identity and changes the web and refresh roles (drops `db_ddladmin`): the runbook's step 1 checks
  the plan touches nothing else.
- Scratch shortcuts listed under "Findings" below (public endpoints, local state, unpinned digests) are unchanged. The probe image is still Python 3.13.
- The nudge workload is still the probe placeholder.

**What PR #12 changed in these files** (the same list as in #12's description):

- `k8s/30-goals-web.yaml`: `GOAL_COACH_ENV=nonprod`; `GOAL_COACH_DB_URL_FILE=/etc/goals/db-url`, from a read-only ConfigMap mount;
  readiness probe `/readyz`, liveness probe `/healthz` (both outside `/api`).
- `k8s/40-goals-refresh.yaml`: the same two environment variables and the same mount.
- `k8s/25-goals-config.yaml` (new): ConfigMap `goals-db` holding the database URL.

**What `port-sql-entra` changed in them:** `GOAL_COACH_DB_AUTH=entra` on web, refresh and the new migrate Job; web: two replicas and a
`wait-for-schema` initContainer; `goals-db` now holds the Azure SQL URL (no user, no password); new `35-goals-migrate.yaml`, a
`goals-migrate` service account and identity, `db_roles` without `db_ddladmin` for web and refresh, and `db_post_migration_sql`.

Scratch follows the real shape (LLD-05): the schema is created by the **migration Job** (`goals-migrate`, its own identity with the only DDL rights), and the web
pods only **wait for the schema** with a read-only check (`wait-for-schema`); nothing migrates inside a web pod. There is no per-pod migrate step.

**When no pod is ready** (a database or Entra outage makes `/readyz` fail on every replica), users do not see the app's maintenance message: the
gateway or load balancer in front returns its own error page, because there is no pod left to answer. `/healthz` does no I/O on purpose, so an
outage makes pods not-ready, never restarting; the kill switch's maintenance message (`off`) is for a database that is up.

## What it proves

| Claim | How it is proven |
|---|---|
| Only `goals-web` can sign a SuccessFactors assertion (CON18 / G-10, enforced by Azure, not by our code) | `probe-goals-web` gets **allowed**, and the signature verifies against the key's public half. `probe-goals-refresh` and `probe-goals-nudge` get **denied** (HTTP 403 from Key Vault RBAC). |
| The signing key can't leave the vault | RSA 2048, `key_opts = sign, verify`, not exportable. The app sends only a 32-byte digest (Track 3 spike). |
| The right role, at the right scope | `Key Vault Crypto User` (or a custom read + sign role) **on the one key**, for `goals-web` only. Never `Key Vault Secrets User`. |
| Database login with no password | Entra-only Azure SQL. Each workload logs in with its own identity's token. Roles per workload: web and refresh read and write, nudge only reads. |
| One image, three workloads (LLD-04) | `goals-web` Deployment, `goals-refresh` and `goals-nudge` CronJobs, each with its own service account and Azure identity. |
| The real app runs in this shape | The app image serves the UI and `/api` with a read-only root filesystem as uid 10001. `goals-refresh` runs the real `app.jobs.refresh_content --fake`. |

`backend/tests/test_deploy_scratch.py` checks the same split statically on every `npm run test:api`. It checks that
no CronJob carries `SF_KEYVAULT_KEY_ID`, that no CronJob runs as `goals-web`, that the only workload role assignment
is `goals-web` on the key, and that no Secrets role is used. If someone breaks the split, CI fails.

## What carries over, and what is throwaway

| File | Status | Carries over as |
|---|---|---|
| `terraform/keyvault.tf` | **Carries over** | The key spec, the role and its scope. Hand it to whoever composes Alaska's Key Vault module. |
| `terraform/identity.tf`, `k8s/10-serviceaccounts.yaml` | **Carries over (the concept)** | One identity per workload, each federated to one service account. Alaska's operator must support this; it is an open LLD-04 question. |
| `terraform/sql.tf` (auth part) | **Carries over** | Entra-only login and per-workload database users and roles. The engine is Azure SQL: Alaska selected it (D37 closed). |
| `k8s/30-…`, `40-…`, `50-…` | Partly | The env split, security context, probes and `concurrencyPolicy: Forbid` become fields in the microservice YAML. |
| `Dockerfile` | Likely carries over | Subject to Alaska's base-image and Aqua scanning rules. |
| `terraform/main.tf`, `aks.tf` | **Throwaway** | Network, cluster and registry are Alaska's platform. |
| `probe/` | **Throwaway** | The test harness. `goals-nudge` uses it as a placeholder until the nudge job exists. |

## Before you start: permissions (the blocker)

You need **Contributor** (you have it) **plus the right to create role assignments** on the resource group. A
subscription Contributor can't grant that to themselves. Create the group, then ask the subscription owner:

> Please grant me **Role Based Access Control Administrator** on resource group `rg-goals-scratch` in our scratch
> subscription. If you want to constrain it, these are the only roles it needs to assign:
> Key Vault Crypto Officer, Key Vault Crypto User, AcrPull, Network Contributor,
> Azure Kubernetes Service RBAC Cluster Admin.

`sign_role = "custom"` (a read + sign only role) also needs **User Access Administrator** or Owner on the group,
because it creates a role definition. The default, `builtin`, does not.

Tools: `az`, `terraform`, `kubectl`, plus `brew install Azure/kubelogin/kubelogin sqlcmd`.

## Run it

All commands run from the repo root.

```bash
# 0. Resource group (you can do this as Contributor), then get the role above granted on it.
az group create -n rg-goals-scratch -l eastus2 --tags purpose=goal-coach-scratch-infra

# 1. Infrastructure (~10 min; AKS is the slow part)
cp deploy/scratch/terraform/terraform.tfvars.example deploy/scratch/terraform/terraform.tfvars   # fill it in
terraform -chdir=deploy/scratch/terraform init
terraform -chdir=deploy/scratch/terraform apply

# 2. Database users, one per workload identity (once; the full ordered, checked procedure is ENTRA-SQL-RUNBOOK.md). Needs admin_ip in tfvars, or paste the SQL into the
#    portal's Query editor for the database instead.
terraform -chdir=deploy/scratch/terraform output -raw db_grants_sql > /tmp/goals-grants.sql
sqlcmd -S "$(terraform -chdir=deploy/scratch/terraform output -raw sql_server_fqdn)" -d goalcoach \
       --authentication-method ActiveDirectoryDefault -i /tmp/goals-grants.sql

# 3. Images, built in Azure as linux/amd64 (your Mac is arm64)
ACR=$(terraform -chdir=deploy/scratch/terraform output -raw acr_name); TAG=$(git rev-parse --short HEAD)
az acr build -r "$ACR" -t "goal-coach:$TAG" .
az acr build -r "$ACR" -t "goals-infra-probe:$TAG" deploy/scratch/probe
#   If ACR Tasks are disabled in the subscription: az acr login -n "$ACR", then
#   docker buildx build --platform linux/amd64 -t "$ACR.azurecr.io/goal-coach:$TAG" --push .   (and the same for the probe)

# 4. Cluster credentials (Entra sign-in via kubelogin; there is no static admin kubeconfig)
az aks get-credentials -g rg-goals-scratch -n "$(terraform -chdir=deploy/scratch/terraform output -raw aks_name)"
kubelogin convert-kubeconfig -l azurecli

# 5. Manifests: fill the templates from the Terraform outputs, then apply (this also starts the probe Jobs)
python3 deploy/scratch/render.py --tag "$TAG"
kubectl apply -f deploy/scratch/k8s/out/
```

### 6. Read the proof

```bash
kubectl -n goals get jobs
for j in probe-goals-web probe-goals-refresh probe-goals-nudge; do kubectl -n goals logs job/$j; done
```

Expected (one JSON line each; `"result": "PASS"` and the Job is Complete):

| Job | `sign.outcome` | `database` |
|---|---|---|
| `probe-goals-web` | `allowed`, `signature_verified: valid` | `connected`, `can_write: true` |
| `probe-goals-refresh` | `denied`, `status: 403` | `connected`, `can_write: true` |
| `probe-goals-nudge` | `denied`, `status: 403` | `connected`, `can_write: false` |

Re-run after a change: `kubectl -n goals delete jobs -l app=probe && kubectl apply -f deploy/scratch/k8s/out/probe-jobs.yaml`.
A first `database` attempt may retry while the serverless database resumes. An `auth_error` usually means the
federated credential's subject doesn't match the namespace or service account.

### 7. The real app

```bash
kubectl -n goals rollout status deploy/goals-web
kubectl -n goals port-forward svc/goals-web 8080:80      # then open http://localhost:8080
kubectl -n goals create job --from=cronjob/goals-refresh refresh-1 && kubectl -n goals logs -f job/refresh-1
kubectl -n goals create job --from=cronjob/goals-nudge nudge-1   # placeholder: the probe, as goals-nudge
```

The app is reachable only through port-forward, never a public address: its identity is still the demo persona
header (no SSO). It runs scripted and with mock connectors: no model calls, no Alaska data.

## Cost and teardown

Roughly a few dollars a day while it exists: the one AKS node and its load balancer are most of it. The serverless
database pauses after an hour idle, and Key Vault and ACR Basic cost very little. Tear it down when done:

```bash
terraform -chdir=deploy/scratch/terraform destroy
az group delete -n rg-goals-scratch     # only if nothing else lives in it
```

## Findings to raise (not solved here, on purpose)

1. **The app is on Azure SQL in code and manifests, not yet proved here.** (Was: each pod kept its own SQLite file.) The ODBC driver, the
   Entra-token hook and the engine tests are done (`npm run test:api:mssql` covers the audit suite and more on Azure SQL Edge, in a container
   with the same driver); the real login is what `ENTRA-SQL-RUNBOOK.md` proves.
2. **Snapshot hand-off across pods: solved by the database** (the snapshots are rows in `connector_snapshot`, written by the refresh job or, in
   mock mode, by the web pod, and read by every replica).
3. **`db_ddladmin` on web and refresh: dropped.** Migrations run as their own step and identity (`goals-migrate`); see "Known gap".
4. **Who can pick a service account.** Workload identity binds the identity to *service account + namespace*. Anyone
   who can create a pod in the namespace can run as `goals-web` and sign. In Alaska, namespace write access must be
   the pipeline only. Ask the platform team how the operator handles this.
5. **The custom role needs `keys/read` as well as `keys/sign/action`.** The app reads the key's public half to
   build what signxml verifies against (`signing.KeyVaultKey`). Read returns only the public key. If Alaska wants
   sign-only, the public key or certificate must come from config instead.
6. **Scratch shortcuts that must not reach Alaska:** Key Vault and SQL with public endpoints (Alaska: private
   endpoints), purge protection off, ACR with a public endpoint, local Terraform state, unpinned base-image digests.
7. **`goals-nudge` doesn't exist yet**: the CronJob runs the probe as a placeholder. `Mail.Send` for it is a separate
   ask (docs/role-context/CUTOVER.md).
