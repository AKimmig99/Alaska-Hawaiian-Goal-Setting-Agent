# Proving Entra-only Azure SQL login in scratch (a runbook, not a deploy)

**Why this exists.** Azure SQL Edge (what `npm run test:api:mssql` uses) can't do Entra, so the code tests prove everything *except* the
real login. This runbook proves it, in the scratch subscription, with PASS and STOP criteria per step. **Nothing here has been run yet**:
the code, Terraform and manifests were checked locally (`terraform fmt`/`validate`, `kubectl apply --dry-run=client`, the unit and
static tests) and never applied. Whoever runs it owns the scratch subscription for the duration; read `README.md` first (permissions, cost).

What it proves: each workload logs in to Azure SQL with its own identity's token (no password), `goals-migrate` is the only identity with DDL
rights, two web replicas share one database, the refresh Job's writes reach the web pods, and the app identities cannot UPDATE or DELETE
audit rows.

All commands run from the repo root. Variables used below:

```bash
TF="terraform -chdir=deploy/scratch/terraform"
SQLSERVER="$($TF output -raw sql_server_fqdn)"; SQLDB="$($TF output -raw sql_database)"
SQLCMD=(sqlcmd -S "$SQLSERVER" -d "$SQLDB" --authentication-method ActiveDirectoryDefault)   # you, as the Entra admin
NS=goals
```

**Rule for every step:** on STOP, do not continue; fix the cause, re-run the step, and note what you changed.

## 0. Before you start

```bash
git rev-parse --short HEAD && git status --short | head -3
```

- **PASS:** you are on the commit being proved (the PR's merge commit or its head) with a clean tree, and `az account show` is the scratch subscription.
- **STOP:** anything else. Do not apply infrastructure from an unknown tree.

## 1. Apply the Terraform

```bash
$TF init && $TF plan -out /tmp/goals.plan && $TF apply /tmp/goals.plan
$TF output -json workload_client_ids | python3 -c "import json,sys; print(sorted(json.load(sys.stdin)))"
```

- **PASS:** apply ends without errors, and the last command prints exactly `['goals-migrate', 'goals-nudge', 'goals-refresh', 'goals-web']`.
  The plan only *adds* the `goals-migrate` identity and federated credential (the other workloads' resources are unchanged; check the plan summary).
- **STOP:** an error, a plan that destroys or replaces an existing identity or the SQL server, or fewer than four client ids.

## 2. Create the database users and roles (before the migration)

```bash
$TF output -raw db_grants_sql > /tmp/goals-grants.sql
"${SQLCMD[@]}" -i /tmp/goals-grants.sql
"${SQLCMD[@]}" -Q "SET NOCOUNT ON; SELECT p.name AS member, r.name AS role_name FROM sys.database_role_members m JOIN sys.database_principals r ON r.principal_id=m.role_principal_id JOIN sys.database_principals p ON p.principal_id=m.member_principal_id WHERE p.name LIKE 'id-goals-%' ORDER BY 1,2" -W -h -1
```

- **PASS:** exactly these rows (suffix differs): `id-goals-migrate-…` has `db_datareader`, `db_datawriter`, `db_ddladmin`; `id-goals-web-…` and
  `id-goals-refresh-…` have `db_datareader`, `db_datawriter`; `id-goals-nudge-…` has `db_datareader`. **Only the migrate identity has `db_ddladmin`.**
- **STOP:** an app identity (web, refresh, nudge) with `db_ddladmin` or `db_owner`, or a missing user.

## 3. Build, render, and run the migration Job (before the workloads)

```bash
ACR=$($TF output -raw acr_name); TAG=$(git rev-parse --short HEAD)
az acr build -r "$ACR" -t "goal-coach:$TAG" .
az acr build -r "$ACR" -t "goals-infra-probe:$TAG" deploy/scratch/probe
python3 deploy/scratch/render.py --tag "$TAG"
kubectl apply -f deploy/scratch/k8s/out/00-namespace.yaml -f deploy/scratch/k8s/out/10-serviceaccounts.yaml \
  -f deploy/scratch/k8s/out/20-networkpolicy.yaml -f deploy/scratch/k8s/out/25-goals-config.yaml -f deploy/scratch/k8s/out/35-goals-migrate.yaml
kubectl -n $NS wait --for=condition=complete job/goals-migrate --timeout=15m
kubectl -n $NS logs job/goals-migrate | tail -3
"${SQLCMD[@]}" -Q "SET NOCOUNT ON; SELECT version_num FROM alembic_version" -W -h -1
```

- **PASS:** the `wait` returns `condition met`; the log's last line is `schema at <head> (was empty)` (head is the newest revision under `backend/app/migrations/versions/`); `alembic_version` holds that revision.
- **STOP:**
  - the Job is `Failed` and the log says `could not get an Entra token for the database (…)`: the workload-identity federation is wrong (the federated credential's subject must be `system:serviceaccount:goals:goals-migrate`, and the pod needs the `azure.workload.identity/use` label);
  - `Login failed for user '<token-identified principal>'`: step 2 didn't run or targeted another database;
  - `The CREATE TABLE permission was denied`: the migrate identity lacks `db_ddladmin` (re-check step 2).
  A serverless database that was paused can refuse the first login while it resumes: the Job retries twice; re-run it (`kubectl -n goals delete job goals-migrate`, apply `35-…` again) once before concluding anything.
- Re-running the Job on a migrated database must print `schema at <head> (was <head>)` and change nothing: run it once more as a check.

## 4. Deny UPDATE and DELETE on the audit table to the app identities (after the migration)

```bash
$TF output -raw db_post_migration_sql > /tmp/goals-post-migration.sql
"${SQLCMD[@]}" -i /tmp/goals-post-migration.sql
"${SQLCMD[@]}" -Q "SET NOCOUNT ON; SELECT pr.name, pe.permission_name, pe.state_desc FROM sys.database_permissions pe JOIN sys.database_principals pr ON pr.principal_id=pe.grantee_principal_id WHERE pe.major_id=OBJECT_ID('dbo.audit_events') AND pe.state_desc='DENY' ORDER BY 1,2" -W -h -1
```

- **PASS:** six rows: `DELETE` and `UPDATE`, state `DENY`, for each of the web, refresh and nudge identities, and none for the migrate identity.
- **STOP:** fewer rows, or `Invalid object name 'dbo.audit_events'` (the migration didn't create it: back to step 3).

## 5. Start web and refresh

```bash
kubectl apply -f deploy/scratch/k8s/out/30-goals-web.yaml -f deploy/scratch/k8s/out/40-goals-refresh.yaml -f deploy/scratch/k8s/out/50-goals-nudge.yaml
kubectl -n $NS rollout status deploy/goals-web --timeout=5m
kubectl -n $NS get pods -l app=goals-web -o wide
```

```bash
for p in $(kubectl -n $NS get pods -l app=goals-web -o name); do
  kubectl -n $NS exec "$p" -c web -- python -c "
from sqlalchemy import text
from app.db import make_engine
e = make_engine(open('/etc/goals/db-url').read().strip())
with e.connect() as c:
    print([c.execute(text(\"SELECT HAS_PERMS_BY_NAME('dbo.audit_events', 'OBJECT', '%s')\" % op)).scalar() for op in ('UPDATE', 'DELETE')])
"
done
kubectl -n $NS logs -l app=goals-web -c web --tail=-1 | grep -c "audit_events permission check failed" || true
```

- **PASS:** the rollout completes with **2/2 pods Ready** (`goals-web` runs two replicas), restart count 0 on both; **each pod prints `[0, 0]`**
  (`HAS_PERMS_BY_NAME` for UPDATE and DELETE on `dbo.audit_events` is 0: the DENY is in effect for the web identity) and the last command prints
  `0` (the app's own startup self-check, which logs an error in nonprod when either is 1, found nothing; in production it would have refused to start).
- **STOP:**
  - a pod printing `1` for UPDATE or DELETE, or the log count above 0: the DENY (step 4) is missing for the web identity, or the identity holds a broader role;
  - a pod stuck in `Init:0/1`: the schema isn't current for it (`kubectl -n goals logs <pod> -c wait-for-schema`), or its login fails (the same causes as step 3, but for `goals-web`);
  - `CrashLoopBackOff` with `The database schema is not up to date`: the migration did not complete (step 3);
  - `GOAL_COACH_DB_AUTH=entra … must not carry`: the ConfigMap URL has a user or password (it must not: re-render).

## 6. `/readyz` on every replica, and a coach session that crosses replicas

```bash
PODS=($(kubectl -n $NS get pods -l app=goals-web -o jsonpath='{.items[*].metadata.name}'))
kubectl -n $NS port-forward "pod/${PODS[0]}" 18081:8000 >/dev/null & PF1=$!
kubectl -n $NS port-forward "pod/${PODS[1]}" 18082:8000 >/dev/null & PF2=$!
sleep 3
curl -s -o /dev/null -w 'readyz A %{http_code}\n' localhost:18081/readyz
curl -s -o /dev/null -w 'readyz B %{http_code}\n' localhost:18082/readyz
SID=$(curl -s -X POST localhost:18081/api/coach/sessions -H 'X-Demo-Persona: noor' | python3 -c "import json,sys; print(json.load(sys.stdin)['session']['id'])")
curl -s -X POST "localhost:18082/api/coach/sessions/$SID/events" -H 'X-Demo-Persona: noor' -H 'Content-Type: application/json' \
  -d '{"event":{"type":"start"}}' | python3 -c "import json,sys; print('changed on B:', json.load(sys.stdin)['changed'])"
kill $PF1 $PF2
"${SQLCMD[@]}" -Q "SET NOCOUNT ON; SELECT (SELECT COUNT(*) FROM coach_session) AS sessions, (SELECT COUNT(*) FROM connector_snapshot) AS snapshots, (SELECT COUNT(*) FROM audit_events) AS audit_rows" -W -h -1
```

- **PASS:** both `readyz` lines print `200`; `changed on B: True` (a session created on one pod continued on the other, so they share the database); the SQL line shows `sessions` ≥ 1, `snapshots` = 2 (the web pod wrote the mock Smartsheet and Graph snapshots), `audit_rows` ≥ 2.
- **STOP:** a non-200 `readyz` (the database login or reachability), or `404 No such coach session` on B (the pods are not sharing a database: check both use the same ConfigMap URL).

Then the Job-to-web hand-off (the reason SQLite per pod couldn't work):

```bash
kubectl -n $NS create job --from=cronjob/goals-refresh refresh-1
kubectl -n $NS wait --for=condition=complete job/refresh-1 --timeout=10m
"${SQLCMD[@]}" -Q "SET NOCOUNT ON; SELECT COUNT(*) FROM role_contexts" -W -h -1
```

- **PASS:** the Job completes (it logged in as `goals-refresh`, a different identity from the web pods) and `role_contexts` has rows the web pods can read.
- **STOP:** the Job fails with a permission error (check its roles in step 2) or leaves `role_contexts` empty.

## 7. The audit table refuses UPDATE and DELETE from the app identity

Run this as the web identity itself, from inside a web pod (it uses the app's own engine, so it is the real login path):

```bash
kubectl -n $NS exec deploy/goals-web -c web -- python -c "
from sqlalchemy import text
from app.db import make_engine
e = make_engine(open('/etc/goals/db-url').read().strip())
with e.connect() as c:
    print('read rows:', c.execute(text('SELECT COUNT(*) FROM audit_events')).scalar_one() >= 1)
for stmt in ('UPDATE audit_events SET event_type = event_type WHERE 1 = 0', 'DELETE FROM audit_events WHERE 1 = 0'):
    try:
        with e.begin() as c:
            c.execute(text(stmt))
        print('ALLOWED:', stmt.split()[0])
    except Exception as ex:
        print('DENIED:', stmt.split()[0], '(permission error 229)' if '229' in str(ex) else '(other error)')
"
```

- **PASS:** `read rows: True`, then `DENIED: UPDATE (permission error 229)` and `DENIED: DELETE (permission error 229)`. (`WHERE 1 = 0` changes nothing even if it were allowed; the permission is checked before the predicate. The append-only triggers are a second wall behind this one: `backend/tests/test_audit.py` proves them on Azure SQL Edge.)
- **STOP:** `ALLOWED` for either (step 4 didn't apply, or the identity holds a broader grant), or `(other error)` (read the message: it may be a login failure rather than a denial, which proves nothing).

## 7b. Runtime negative checks as the web identity, from the probe image

Step 7 ran inside a web pod. This one runs as the web identity through the probe image (`pyodbc` and `azure-identity` already there), as a throwaway Job
on the `goals-web` service account, and checks two things the app must never be able to do:

```bash
ACR=$($TF output -raw acr_login_server); TAG=$(git rev-parse --short HEAD)
kubectl -n $NS apply -f - <<YAML
apiVersion: batch/v1
kind: Job
metadata: { name: probe-web-denials, namespace: $NS }
spec:
  backoffLimit: 0
  activeDeadlineSeconds: 300
  template:
    metadata: { labels: { app: probe, azure.workload.identity/use: "true" } }
    spec:
      serviceAccountName: goals-web
      automountServiceAccountToken: false
      restartPolicy: Never
      securityContext: { runAsNonRoot: true, runAsUser: 10001, runAsGroup: 10001, seccompProfile: { type: RuntimeDefault } }
      containers:
        - name: denials
          image: $ACR/goals-infra-probe:$TAG
          command: ["python", "-c"]
          args:
            - |
              import os, struct, pyodbc
              from azure.identity import WorkloadIdentityCredential
              tok = WorkloadIdentityCredential().get_token("https://database.windows.net/.default").token.encode("utf-16-le")
              attrs = {1256: struct.pack(f"<I{len(tok)}s", len(tok), tok)}
              cs = "Driver={ODBC Driver 18 for SQL Server};Server=tcp:$SQLSERVER,1433;Database=$SQLDB;Encrypt=yes;TrustServerCertificate=no"
              conn = pyodbc.connect(cs, attrs_before=attrs, autocommit=True, timeout=30)
              ok = True
              for label, stmt in (("CREATE TABLE", "CREATE TABLE dbo.zz_probe_denied (a int)"), ("DELETE audit_events", "DELETE FROM dbo.audit_events WHERE 1 = 0")):
                  try:
                      conn.execute(stmt)
                      print("ALLOWED:", label); ok = False
                  except pyodbc.Error as e:
                      code = e.args[0] if e.args else ""
                      print("DENIED:", label, "(SQLSTATE", code + ")" if "42000" in str(code) and "permission" in str(e).lower() else "(not a permission error)")
                      ok = ok and "permission" in str(e).lower()
              raise SystemExit(0 if ok else 1)
          env: []
          resources: { requests: { cpu: 50m, memory: 128Mi }, limits: { cpu: 500m, memory: 256Mi } }
          securityContext: { allowPrivilegeEscalation: false, readOnlyRootFilesystem: true, capabilities: { drop: ["ALL"] } }
          volumeMounts: [{ name: tmp, mountPath: /tmp }]
      volumes: [{ name: tmp, emptyDir: {} }]
YAML
kubectl -n $NS wait --for=condition=complete job/probe-web-denials --timeout=5m; kubectl -n $NS logs job/probe-web-denials; kubectl -n $NS delete job probe-web-denials
```

- **PASS:** the Job completes and prints `DENIED: CREATE TABLE (SQLSTATE 42000)` and `DENIED: DELETE audit_events (SQLSTATE 42000)`: the web identity gets *permission denied* for
  both (error 262 for `CREATE TABLE`, 229 for the DELETE, both SQLSTATE 42000 with "permission" in the message).
- **STOP:** `ALLOWED:` for either (the web identity holds DDL rights or no DENY: step 2 or 4), or `(not a permission error)` (a login or network failure proves nothing:
  fix that and re-run), or the Job `Failed` without those lines.

## 8. Result

Record the date, the commit, and each step's PASS or STOP in the PR or the scratch README. **Done means steps 1 to 7b all PASS.** Teardown is in `README.md` ("Cost and teardown").
