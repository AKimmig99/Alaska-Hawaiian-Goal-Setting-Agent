# Cutover runbook: role context from Alaska's real SharePoint

Audience: an agent or engineer with **no prior context**. Follow the steps in order. Every step has an exact
command and a pass/fail rule. **No code change is needed at cutover, only configuration.** If a step tells you to
change code, stop: something is wrong; report it.

Items marked **TO CONFIRM ON THE FIRST REAL RUN** were built and tested against the fake SharePoint
(`backend/app/connectors/graph/fake_library.py`) only. They are assumptions about Alaska's real library, not
facts. Record what you actually see in the "First-run findings" table at the end.

## 0. What this is

Role-specific goals. A scheduled job (`goals-refresh`) reads the job-description (JD) library on SharePoint,
cleans each Word file (keeps only summary, responsibilities and skills sections; **rejects** any JD that mentions
pay), and stores the result in the `role_contexts` table. At session start the web app looks up the signed-in
person's SuccessFactors job title, finds the JD with the same normalised title, and passes the cleaned text to the
agent. No match means no role context and the agent uses the role-family vocabulary (the pre-existing behaviour).

Where each part runs (LLD-04, CON18, LLD-02):

| Process | Reads | Holds |
|---|---|---|
| `goals-refresh` (CronJob) `python -m app.jobs.refresh_content` | SharePoint via Graph `Sites.Selected` (app-only) | the Graph certificate and key (files) and the database credential; **never** a SuccessFactors credential |
| `goals-web` (Deployment) | SuccessFactors as the person; `role_contexts` from the database | the SuccessFactors credentials and the database credential; **never** a Graph credential |

A structural test (`backend/tests/test_role_context_credentials.py`) enforces that the web app cannot import the
JD reader or the refresh code. Do not "simplify" this by giving the web app a Graph credential.

Design notes: `docs/role-context/DESIGN.md`. Spec: the plan note "Alaska-Goals-Role-Context-Plan".

## 1. Values to obtain, and where each goes

All values are environment variables on the **CronJob** (`goals-refresh`) unless stated. Names only here; never
put a value in git, a ticket or a log. Secrets are **files** mounted into the pod, and the variable holds the
**path**. There is no client-secret option for this job on purpose.

| # | Value | Variable | Who provides it | Notes |
|---|---|---|---|---|
| 1 | Entra tenant (directory) id | `JD_TENANT_ID` | Alaska identity team | GUID |
| 2 | App registration (client) id | `JD_CLIENT_ID` | created in step 2 | GUID |
| 3 | Certificate (public, PEM) | `JD_CLIENT_CERT_PATH` | you generate it; upload the public part to the app registration | file mount, e.g. `/var/run/secrets/jd/client.pem` |
| 4 | Private key (PEM, unencrypted) | `JD_CLIENT_KEY_PATH` | you generate it | file mount, e.g. `/var/run/secrets/jd/client.key`; from Key Vault CSI or the SDP secret mechanism (**open item**) |
| 5 | SharePoint hostname | `JD_SITE_HOST` | Alaska | e.g. `<tenant>.sharepoint.com`, no scheme |
| 6 | Site path | `JD_SITE_PATH` | Alaska | e.g. `/sites/<site>`; **the narrowest site that holds the JD library** (D38). Alternative: `JD_SITE_ID` (then host and path are not needed) |
| 7 | Document library name | `JD_LIBRARY_NAME` | Alaska | the library's display name, exactly. **TO CONFIRM** (the plan's open question: which site and library) |
| 8 | Folder inside the library | `JD_FOLDER` | Alaska | optional; empty means the library root; no leading slash |
| 9 | Heading synonyms | `JD_HEADINGS_FILE` | you, after the first dry run | optional; defaults to `backend/app/rolecontext/headings.yaml` |
| 10 | Title aliases | `JD_ALIASES_FILE` | you, after step 7 | optional; defaults to `backend/app/rolecontext/aliases.yaml` |
| 11 | Database URL | `GOAL_COACH_DB_URL` | Alaska DBA (LLD-05) | the **same** database as `goals-web`; migrations have an owner (LLD-04), see step 9 |
| 12 | Mode | `JD_MODE` | you | `live` for the real library; unset or `mock` is the fake. Anything else is refused |

Also needed, **not** variables: the SDP microservice file entry for the CronJob (step 10).

For the web Deployment: no new secrets. It needs the same `GOAL_COACH_DB_URL` as the job, and, for the existing
SuccessFactors reads, the variables it already has. Two optional SuccessFactors settings name the User properties
for job code and career step: `SF_USER_JOB_CODE_PROPERTY` (default `jobCode`) and `SF_USER_CAREER_STEP_PROPERTY`
(default `none`). **TO CONFIRM** the real property names on the first real read of a User.

One more web setting, **fail closed**: `EXISTING_GOALS_FIELDS` (`name` by default, or `name,metric`) decides what
text of the person's current-year goals reaches the model. With `name` only the Goal Description is sent. Set
`name,metric` **only after Alaska confirms** that SuccessFactors "metric" (Measure of Success) is not used for
progress notes, achievement or manager remarks (CON23: no past performance). Anything else is a config error.

## 2. Entra app registration and the `Sites.Selected` grant (D38)

Two steps, two different actors (LLD-02). Do not ask for `Sites.Read.All` or `Files.Read.All`: Kerry Bremer's
constraint is no standing broad read.

**2a. Registration (Alaska identity team).** Request an app registration named e.g. `Goal Setting Agent`:
- API permission: Microsoft Graph, **Application** permission `Sites.Selected` (no other permission for this job;
  `Mail.Send` is the nudge job's and is a separate ask). Admin consent granted.
- Credential: **certificate** (upload the public PEM from value 3). No client secret.
- Record the application (client) id (value 2) and tenant id (value 1).

Generate the certificate and key yourself (the private key never leaves your side):

```bash
openssl req -x509 -newkey rsa:3072 -sha256 -days 365 -nodes \
  -keyout client.key -out client.pem -subj "/CN=goal-setting-refresh"
```
PASS: `client.pem` and `client.key` exist; `openssl x509 -in client.pem -noout -enddate` prints a future date.
Send **only `client.pem`** to the identity team. Put `client.key` into the secret store (step 3), then delete
the local copy. Calendar the certificate expiry; rotation is a new file and a new upload, no code change.

**2b. Per-site grant (a tenant administrator).** Grant the app **read** on the **narrowest site that holds the
JD library**. The grant covers the whole site including child sites, so do not grant a parent. Needs an admin (or
an app with `Sites.FullControl.All`). Get the site id first (an admin, Graph Explorer):

```
GET https://graph.microsoft.com/v1.0/sites/<hostname>:<site path>      -> copy "id"
POST https://graph.microsoft.com/v1.0/sites/<siteId>/permissions
{
  "roles": ["read"],
  "grantedToIdentities": [
    { "application": { "id": "<JD_CLIENT_ID>", "displayName": "Goal Setting Agent" } }
  ]
}
```
PASS: the POST returns 201 and the body's `roles` is exactly `["read"]`. FAIL: `roles` contains `write` or the
grant is on a parent site: delete the permission (`DELETE /sites/<siteId>/permissions/<permissionId>`) and redo it.

Verify the behaviour in Alaska's tenant, do not trust this note (LLD-02: "the admin path varies"). **TO CONFIRM
ON THE FIRST REAL RUN**: that `GET /sites/<siteId>/drives` lists the JD library for this app, and that listing
a different site returns 403.

## 3. Mount the certificate and key (files, no env secrets)

Mount `client.pem` and `client.key` read-only into the **CronJob only**, at the paths in `JD_CLIENT_CERT_PATH`
and `JD_CLIENT_KEY_PATH`. Do not mount them on `goals-web`. Do not put key material in an environment variable,
a ConfigMap, the image, or git. How SDP mounts secrets is an **open item** (LLD-04: SDP's one-YAML microservice
file); until answered, use whatever file mount SDP supports (Key Vault CSI driver or a Secret volume).

PASS: inside the running pod `test -r "$JD_CLIENT_KEY_PATH" && test -r "$JD_CLIENT_CERT_PATH"` exits 0, and
`env | grep -c -i -E 'BEGIN (RSA )?PRIVATE KEY'` prints `0`.

## 4. Step: `jd:check-config` (no calls)

Validates the live configuration **without any network call or token request**. Run it where the CronJob's
environment and mounts are present (a one-off Job from the same image, or `kubectl exec` into a debug pod with
the CronJob's spec). From `backend/`:

```bash
JD_MODE=live npm run jd:check-config
# equivalent: cd backend && JD_MODE=live python -m app.jobs.jd_check_config
```
PASS: exit code 0 and every line starts with `PASS`; the lines cover every variable in section 1 (by name),
that the key matches the certificate, that the headings and aliases files load, and that no SuccessFactors
credential variable is set (CON18). FAIL: any `FAIL` line (it names the variable, never the value) or a non-zero
exit. Fix the named variable and re-run. Do not continue until it passes.

## 5. Step: `jd:refresh --dry-run` (reads SharePoint, writes nothing)

First call to Graph. Writes **nothing**: it lists the library and downloads files to classify them, then prints
what a real run would change.

```bash
JD_MODE=live npm run jd:refresh -- --dry-run
```
PASS: exit code 0; the summary shows `listed > 0`; every `.docx` is classified `add`, with a status
(`ok`, `rejected`, `no_headings`, `ambiguous`) and a reason **category** (never text); the database is unchanged
(`SELECT count(*) FROM role_contexts` is the same before and after).

FAIL and what it means:
- exit 1: configuration. Re-run step 4.
- exit 2 with `403`/`accessDenied`: the grant in step 2b is missing or on the wrong site.
- exit 2 with `itemNotFound`: `JD_SITE_PATH`, `JD_LIBRARY_NAME` or `JD_FOLDER` is wrong.
- `listed = 0`: wrong library or folder, or the files are not `.docx`. The job refuses to prune and exits 2.
- Many `no_headings`: the real heading styles differ from the assumption below; go to step 7.

**TO CONFIRM ON THE FIRST REAL RUN** (assumptions built and tested against the fake only):
1. The files are Word `.docx`, one per role, **titled with the role name** ("Data Engineer.docx"). Other
   extensions are skipped and counted, never read.
2. Section headings use Word heading styles or short bold paragraphs, and their wording matches the synonyms in
   `backend/app/rolecontext/headings.yaml`.
3. Graph paging: the library listing follows `@odata.nextLink` on the Graph origin; the real page size and link
   shape are unverified. A listing with more than one page must give the same count as the browser view.
4. The drive item `eTag` changes when the file is edited, so unchanged files are skipped.
5. The `/content` download redirects (302) to a short-lived pre-authenticated URL (the existing team-goals
   connector assumes the same).
6. Throttling: `Retry-After` is honoured (LLD-02); a throttled run waits, it is not an error.
7. **Title matching.** The JDs are Word files titled with the role name, so matching is by normalised title
   (case, punctuation, whitespace). Are the titles **unique across levels** ("Data Engineer" vs "Senior Data
   Engineer"), and do they **match SuccessFactors `User.title`**? If not, extend the alias map (step 7); two files
   with the same normalised title become `ambiguous` and are not used.
8. **Job code.** Do any JDs carry a job code in the file name or in the library's metadata? Matching on it
   is **not built**: it would need a **small code change** (a second lookup key in `rolecontext/matching.py`, the
   job code stored in `role_contexts`, and reading the library's columns in the job). If the title match rate
   from step 7 is poor and job codes exist, raise it as a change request rather than working around it.
9. **SuccessFactors "metric" (Measure of Success).** Is it used for progress, achievement or manager remarks?
   If yes, leave `EXISTING_GOALS_FIELDS=name`. Confirm with Alaska before ever setting `name,metric`.

## 6. Step: record the reject counts, and STOP if `pay_terms` dominates

Do this straight after the first real dry run in step 5, before touching any config.

1. From the dry run's summary, record the number of JDs per outcome: `add` with status `ok`, and `rejected` per
   **reason category** (`currency`, `number_range`, `figure`, `per_period`, `salary`, `compensation`, `bonus`,
   `grade`, `band`, `pay_terms`), plus `no_headings`, `ambiguous`, `unreadable` and `empty`. Write them in the
   findings table (section 13). Count only categories, never JD text.
2. Compute `pay_terms` rejections divided by `listed` (JDs listed in the library).

STOP if more than about a quarter (25%) of the JDs are rejected for `pay_terms`. Do not run steps 7 or 8. Review
which JDs and why **before** tuning `headings.yaml` or the word list: with the owner of the JDs, read each
rejected JD's sections to see which word fired. Common airline words will false-reject:
- "allowance" (as in baggage allowance);
- "stock" (as in stock levels, spares);
- "benefits" (as in "benefits the team").

The fix is **narrower phrases** ("benefits package", "stock options", "car allowance"), **never dropping the
check**: a false reject only falls back to the role-family vocabulary, a missed pay mention reaches the model.
Narrowing the word list is a code change (`_PAY_TERMS` in `backend/app/rolecontext/clean.py`) that needs a
review and new fixtures; raise it as a change request, do not edit it in place at cutover. Re-run step 5 after it
ships and record the counts again.

PASS otherwise (25% or fewer, and every `pay_terms` rejection is a genuine pay mention or accepted as a fallback):
continue to step 7.

## 7. Step: review `jd:export`, then fill in the alias map

`jd:export` reads the database, and the dry run writes nothing. So the review runs against a **scratch database**,
never the real one: a normal refresh into a throwaway SQLite file. This reads SharePoint again (read-only) and
writes only the scratch file.

```bash
export REVIEW_DB=sqlite:////tmp/jd-review.db          # scratch only; delete it afterwards
GOAL_COACH_DB_URL=$REVIEW_DB JD_MODE=live npm run jd:refresh
```
PASS: exit 0, same counts as the dry run in step 5.

Get the SuccessFactors job titles actually in use (an HR/SuccessFactors admin exports distinct `User.title`
values for the pilot population, one per line, to `titles.txt`; no names, no ids).

```bash
GOAL_COACH_DB_URL=$REVIEW_DB JD_MODE=live npm run jd:export -- --titles titles.txt
```
`jd:export` prints (a) every stored JD **as it would reach the model**, (b) the **rejected** list (title, status,
reason category), (c) the **unmatched** list (each SuccessFactors title that finds no usable JD, with the reason
category: `no_match`, `ambiguous`, `unusable`).

Review and decide, with Talent/HR:
1. Read (a) in full. PASS only if no sentence contains pay, grade, band, ratings or personal data, and nothing
   reads as an instruction to the model. If anything does: stop, do not run step 8, report it.
2. For each **rejected** JD: the reason category says which rule fired (`currency`, `number_range`, `per_period`,
   `grade`, `band`, `salary`, `bonus`, `compensation`). A rejection is **correct behaviour**: the JD is not used
   and those roles fall back to the role-family vocabulary. Do not loosen the rule to get a JD in. Ask the
   JD's owner to remove the pay text from the **summary/responsibilities/skills** sections, or accept the fallback.
3. For each **`no_headings`** JD: add the real heading wording to `headings.yaml` (synonyms only), re-run the
   dry run. This is config, not code.
4. For each **`ambiguous`** title: two files normalise to the same title (case, punctuation, whitespace). Ask
   Alaska to rename or remove one.
5. For each **unmatched** SuccessFactors title that has a JD under a different name: add an alias in
   `aliases.yaml` (the file `JD_ALIASES_FILE` points at):
   ```yaml
   aliases:
     "Cargo Account Manager": "Sales Account Manager"   # SuccessFactors title -> JD title
   ```
   Both sides are normalised when loaded. An alias whose target is not a JD is simply unmatched. A title listed
   twice is a config error. Re-run `jd:check-config` after editing.
6. Unmatched with no JD at all is fine: that role uses the role-family vocabulary.

PASS: (a) reviewed and clean; every rejection explained; alias map updated; re-running the export (against
`$REVIEW_DB`, after another scratch refresh if `headings.yaml` changed) shows the expected matches. Record the
matched/unmatched counts, then `rm /tmp/jd-review.db`.

## 8. Step: the real refresh

```bash
JD_MODE=live npm run jd:refresh
```
PASS: exit 0; the summary counts equal the dry run's; `SELECT status, count(*) FROM role_contexts GROUP BY status`
matches the dry run. Run it a **second time**: PASS only if every file is `unchanged` and zero files are
downloaded (idempotent). The job is safe to re-run at any time.

## 9. Migrations and the web side

The `role_contexts` table is created by `app.db.make_engine` (a POC exception to LLD-05). In Alaska's environment
**migrations need an owner** (LLD-04: an initContainer or a one-shot Job, not web startup racing across
replicas). Until the DBA's migration exists, run the refresh Job once so the table is created before the web
Deployment's first session. **TO CONFIRM**: Alaska's DBA's expected schema management (Alembic in LLD-05).

No web configuration changes for this feature beyond the shared `GOAL_COACH_DB_URL`. Roll out `goals-web` with
the new image **after** the first refresh has populated the table; with an empty table every person falls back
to the role-family vocabulary, which is safe.

## 10. Scheduling (SDP CronJob): an open item

LLD-04: `goals-refresh` is a CronJob with `concurrencyPolicy: Forbid` (an overrunning refresh must never start a
second copy), idempotent (upsert by normalised title), same image as `goals-web`, entrypoint
`python -m app.jobs.refresh_content`, credentials mounted on the CronJob only. DR26 sets the content refresh
cadence at about monthly; JD edits are rare, so monthly plus a manual run after a known JD change is enough
(`kubectl create job --from=cronjob/goals-refresh manual-1`).

**Open (LLD-04, 2026-11-10):** SDP exposes one custom resource (the "microservice file") and may not express
scheduled workloads or per-workload mounts. Until SDP's answer is known: ask whether the microservice file can
declare (a) a CronJob with `concurrencyPolicy: Forbid`, (b) a different secret mount per workload. If SDP cannot,
the fallback is a second SDP object for the job, never a Graph credential on the web Deployment.

Reference manifest if Alaska authors resources directly:

```yaml
apiVersion: batch/v1
kind: CronJob
metadata: { name: goals-refresh }
spec:
  schedule: "0 6 1 * *"            # monthly, 06:00 on the 1st; adjust to Alaska's window
  concurrencyPolicy: Forbid
  successfulJobsHistoryLimit: 3
  failedJobsHistoryLimit: 3
  jobTemplate:
    spec:
      backoffLimit: 2
      template:
        spec:
          restartPolicy: Never
          containers:
            - name: refresh
              image: <the same image as goals-web>
              command: ["python", "-m", "app.jobs.refresh_content"]
              env:                  # names from section 1; values from config, never secrets
                - { name: JD_MODE, value: "live" }
                - { name: JD_CLIENT_CERT_PATH, value: /var/run/secrets/jd/client.pem }
                - { name: JD_CLIENT_KEY_PATH, value: /var/run/secrets/jd/client.key }
                # JD_TENANT_ID JD_CLIENT_ID JD_SITE_HOST JD_SITE_PATH JD_LIBRARY_NAME JD_FOLDER GOAL_COACH_DB_URL
              volumeMounts: [{ name: jd-cert, mountPath: /var/run/secrets/jd, readOnly: true }]
          volumes: [{ name: jd-cert, secret: { secretName: goals-refresh-jd } }]
```
Do **not** set `SF_*` variables on the CronJob: the job refuses to start with `SF_KEYVAULT_KEY_ID` or
`SF_IAS_PRIVATE_KEY_PATH` set (CON18).

## 11. Smoke checks (after step 8 and the web rollout)

1. Database: `SELECT normalised_title, status, reason, fetched_at FROM role_contexts ORDER BY 1`. PASS: one row
   per library `.docx` (ambiguous groups count once), no `section_*` text in any non-`ok` row.
2. Web, as a real signed-in person whose title has a JD: `GET /api/role-context`. PASS: `match` is `matched`,
   `roleDescription.title` is the JD's title, and the role card in the UI reads "Role description: <JD title>,
   <date>".
3. As a person whose title has **no** JD: PASS: `match` is `unmatched`, the card reads "No role description
   found", and the coach still works (role-family vocabulary).
4. Start a coach session as (2): PASS: the draft options lean to the role; no pay, grade, band or rating wording
   appears in any coach reply.
5. G-12: with telemetry on, grep the application logs and the audit table for a distinctive phrase from a JD and
   from the person's goals. PASS: zero hits.
6. CON18: `kubectl exec` into the CronJob's pod: `env | grep '^SF_'` prints nothing. Into the web pod:
   `env | grep -E '^JD_CLIENT_(CERT|KEY)_PATH'` prints nothing.

## 12. Rollback

Rolling back is data and config, not code:
- **Stop using JDs entirely:** `DELETE FROM role_contexts;` (or suspend the CronJob and truncate). Every person
  falls back to the role-family vocabulary immediately; no deploy needed.
- **One bad JD:** the JD's owner fixes or removes the file and the next refresh updates or prunes it; to act now,
  `DELETE FROM role_contexts WHERE normalised_title = '<title>';` then suspend the CronJob until the file is fixed
  (otherwise the next run restores it).
- **Revoke access:** `DELETE /sites/<siteId>/permissions/<permissionId>` (admin) removes the app's read; or remove
  the certificate from the app registration. The job then fails with 403, the table keeps the last good data.
- **Suspend the job:** `kubectl patch cronjob goals-refresh -p '{"spec":{"suspend":true}}'`.
PASS: after any rollback, `GET /api/role-context` for the affected role returns `match: unmatched` and a coach
session still starts.

## 13. First-run findings (fill in; keep with the ticket)

| Assumption | Observed on the real library | Config or follow-up |
|---|---|---|
| Dry-run reject counts per reason category (step 6); `pay_terms` share of listed JDs | | narrower phrases, if over about 25% |
| Files are `.docx`, titled with the role name | | |
| Heading styles and wording | | `headings.yaml` |
| Paging (`@odata.nextLink`, page size) | | |
| `eTag` changes on edit | | |
| `/content` 302 download | | |
| `Sites.Selected` grant and the narrowest site | | |
| SuccessFactors `User.title` vs JD titles (match rate) | | `aliases.yaml` |
| SuccessFactors job code and career step property names | | `SF_USER_*` |
| Goal `metric` (Measure of Success): free of progress notes and remarks? Only then `EXISTING_GOALS_FIELDS=name,metric` | | `EXISTING_GOALS_FIELDS` |
| JD titles unique across levels and equal to SuccessFactors titles | | `aliases.yaml` |
| Job code in JD file name or metadata (matching on it needs a small code change) | | change request |
| SDP CronJob and secret mount support | | LLD-04 |
