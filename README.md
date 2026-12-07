# Goal Coach (demo)

A clickable proof of concept for Alaska Airlines' goal-setting coach: a person writes their
performance goals in the same shape as Career Runway's *Create Performance Goal* form, and can ask
a coach to help them think a goal through.

A React front end talks to a Python (FastAPI) back end, which is the adapter layer ADR-006 asks for.
**The coach is a deterministic scripted stub behind that back end. There is no AI model and no
model call of any kind.** It asks five questions about the person's work, then fills role-specific
templates with their answers. Every draft is labelled "Scripted draft (demo)". The `GoalCoach`
protocol in `backend/app/coach/scripted.py` is the seam a real coaching service would plug into
later, server-side.

The page also shows each person's goals **already submitted in Career Runway** for this period and
for past periods, and **where those goals connect**: the enterprise plan's initiatives for their
division and their division's and team's goals. These come through three connectors
(SuccessFactors, Smartsheet, Microsoft Graph) that are **mock by default**: the real clients run
against in-process fakes serving invented data, and everything they show is labelled mock. Nothing
reads or writes a real Career Runway, SuccessFactors, Smartsheet or SharePoint. See
[Connectors](#connectors).

People leaders also get two team views: **Team goals**, a read-only look at what each person on
their team has submitted, and **Team insights**, a heatmap of the skill themes in those goals to
show where upskilling could help most, next to the division's and team's goals. Both read only
submitted goals through the (mock) SuccessFactors connector: a person's drafts and revisions stay
private to them, and nothing shows who has used the app.

## Run it

Prerequisites: Node 22+ and Python 3.13+ (CI uses 3.14).

```bash
npm install
pip install -r backend/requirements-dev.txt   # into a venv of your choice
```

```bash
npm run dev        # API on 127.0.0.1:8000 + Vite on http://127.0.0.1:5173 (proxies /api)
npm run build      # typecheck (tsc -b) + production build into dist/
npm start          # one process on http://127.0.0.1:8000: the API plus the built bundle
npm test           # node:test for the UI-side helpers
npm run test:api   # pytest for the back end (coach, drafts, API)
npm run lint       # oxlint
npm run test:api:cov         # pytest with a Cobertura XML report: coverage/backend-cobertura.xml (gitignored)
npm run test:cov             # node:test with an LCOV report: coverage/frontend.lcov (gitignored; counts only files the tests import)
npm run test:csp             # Playwright sweep of the production-mode build for CSP violations (one-time: npm run test:csp:install)
npm run test:csp:firefox:docker  # the Firefox project alone, inside Microsoft's Playwright image (Docker): for macOS hosts where Playwright's Firefox won't launch
npm run connectors:ping      # call every connector endpoint and print one table (mock by default)
npm run connectors:refresh   # the job: read Smartsheet + Graph, write the snapshots to the database
```

The npm scripts run `python3`; set `PYTHON` to use another interpreter, e.g.
`PYTHON=~/.venvs/goal-coach/bin/python npm run dev`. `npm run dev:api` and `npm run dev:web` run the
two halves in separate terminals if you prefer.

Saved drafts live in SQLite at `var/goal-coach.db` (gitignored). "Reset demo" in the footer clears
every demo person's drafts, revisions and coach conversations. Coach conversations are stored in the database too, so any
replica can serve any turn, and are deleted after 24 idle hours (see [Database migrations and engines](#database-migrations-and-engines)).

## Running in a container

One image serves all workloads; the command picks the workload. It is built for Alaska's SDP admission
rules: non-root UID above 10000, read-only root filesystem, no capabilities, nothing baked in that is
environment-specific. Build, smoke-test and scan it with:

```bash
npm run container:smoke   # build, run read-only as UID 10001 with --cap-drop ALL, probe, run a job, check `env`
npm run container:scan    # Trivy (aquasec/trivy, pinned) on the image; writes docs/port/trivy.txt
```

**Image.** Three stages in `Dockerfile`: Node builds the Vite bundle (discarded), a Python stage installs
`backend/requirements.txt` into a venv (wheels only), and the final stage is Python only: the venv,
`backend/app`, `fixtures/` and `dist/`. User `app`, UID/GID 10001, `/app` owned by root. `PYTHONDONTWRITEBYTECODE=1`.
`GOAL_COACH_ENV=production` is the image default, so a forgotten setting fails safe. No pip, no shell
scripts, no SQLite file.

**Entrypoints** (all `WORKDIR /app/backend`):

| Workload | Command |
|---|---|
| web (image default) | `python -m uvicorn app.web:api --host 0.0.0.0 --port 8000` |
| role-context refresh job | `python -m app.jobs.refresh_content` |
| Smartsheet and Graph snapshot job | `python -m app.connectors.refresh` |
| other jobs | `python -m app.jobs.jd_check_config`, `app.jobs.jd_export`, `app.audit_cli`, ... |

A migrate Job (planned with Alembic) is another `python -m app.<module>` command on the same image: set it as
the container `command`, nothing in the image changes.

**Read-only filesystem.** Everything is read-only except what you mount. Mount one `emptyDir` at `/tmp`
(`HOME` and `TMPDIR` point there). The image also sets `CONNECTORS_SNAPSHOT_DIR=/tmp/connectors`: the web
process writes mock snapshots there at start, and the refresh job writes its snapshots there. Snapshots on a job's
`emptyDir` are not visible to web pods; moving them into the database is a later phase. Anything else you add
(a cache) needs its own `emptyDir` and a documented path.

**Probes** (outside `/api`, so they are not on the APIM route and not in the OpenAPI document):
- `GET /healthz`: liveness. The process is up; no I/O.
- `GET /readyz`: readiness. Opens one connection and runs `SELECT 1`; a bare 503 with no detail on failure. It
  creates and assumes no table.

**Environment and files.**

| Name | Kind | Notes |
|---|---|---|
| `GOAL_COACH_ENV` | value | `local` \| `demo` \| `nonprod` \| `production` (image default `production`) |
| `GOAL_COACH_DB_URL_FILE` | **path** | required outside local; the URL can carry a password. No default database. |
| `GOAL_COACH_DIST` | value | set by the image to `/app/dist` |
| `ANTHROPIC_FOUNDRY_API_KEY_FILE` | **path** | with `GOAL_COACH_MODE=live`; plus `ANTHROPIC_FOUNDRY_RESOURCE` or `_BASE_URL` |
| `SMARTSHEET_ACCESS_TOKEN_FILE` | **path** | refresh job, with `SMARTSHEET_MODE=live` |
| `LANGFUSE_PUBLIC_KEY_FILE`, `LANGFUSE_SECRET_KEY_FILE` | **path** | with `TELEMETRY_EXPORTER=otlp` |
| `SF_SAML_CERT_PATH`, `SF_IAS_PRIVATE_KEY_PATH`, `GRAPH_CLIENT_CERT_PATH`, `GRAPH_CLIENT_KEY_PATH`, `JD_CLIENT_CERT_PATH`, `JD_CLIENT_KEY_PATH` | path | already files before this change |

Setting both `NAME` and `NAME_FILE` is refused (a leftover value would still sit in `/proc/<pid>/environ`). The bare
`NAME` form (the secret itself in the environment) by `GOAL_COACH_ENV`: **local** allows it, **demo** allows it with a
warning naming the variable, **nonprod and production refuse to start**. `GRAPH_CLIENT_SECRET` is no longer read: Graph
takes a certificate and key only.

**Azure credential** (SF `saml-keyvault`): `local` uses `DefaultAzureCredential` (`az login`); every other environment
uses `WorkloadIdentityCredential` only, from `AZURE_CLIENT_ID`, `AZURE_TENANT_ID` and `AZURE_FEDERATED_TOKEN_FILE`.
Outside local the app refuses to start if `AZURE_CLIENT_SECRET`, `AZURE_CLIENT_CERTIFICATE_PASSWORD` or `AZURE_PASSWORD` is set.

**Security headers**, on the bundle and on API responses: a CSP (`default-src 'none'`, scripts and styles from
the same origin only, no inline script or style, `frame-ancestors 'none'`), `X-Content-Type-Options: nosniff`,
`Referrer-Policy: no-referrer`, and HSTS whenever `GOAL_COACH_ENV` is not `local`. Scripts, styles, fonts and
images are `'self'` only: no web font loads (Auro's system-sans fallback; the AS Circular switch is `public/fonts/as-circular.css`), and Vite inlines no asset as a `data:` URI (`assetsInlineLimit: 0`). `npm run test:csp` (Playwright,
pinned; first `npm run test:csp:install`, which puts Chromium, Firefox and WebKit in the git-ignored `.cache/playwright`) walks
every screen of the production-mode build, in all three browsers, with axe (WCAG 2.1 AA) on each (persona switch, the coach to a draft, save, role card, team view and
insights, reset) and fails on any `securitypolicyviolation` or any request that leaves the origin. `/api/docs` and
`/api/openapi.json` exist only for `local` and `demo`; the OpenAPI page gets only `frame-ancestors 'none'`
because it loads its scripts from a CDN.

**Provisional, to confirm with Alaska:**
- **Base image.** `python:3.14-slim` (Debian 13) and `node:22-slim`, official images pinned by digest. Alaska's
  approved list isn't known. The final stage runs `apt-get upgrade` to take security fixes the pinned digest
  lacks, so a rebuild is not bit-for-bit reproducible; bump the digests and re-run `npm run container:scan`.
- **CSP.** Written for this bundle, everything `'self'`. Alaska's own policy and the APIM and App Gateway header
  handling aren't known.
- **Trivy is not Aqua.** The gate here is fixable HIGH and CRITICAL vulnerabilities (Trivy 0.75.0). Aqua's rules and
  its 7-day grace for unfixed findings are as described in the porting plan, not verified. Trivy's informational
  secret scan flags `{*****}` placeholders in docstrings of the pinned `anthropic` SDK (false positives, third-party
  files); Aqua may flag the same.
- **Probes, UID, read-only root, `emptyDir` mounts** are written to the Kyverno rules as listed in the plan; the
  rules' own status column was blank, so nothing is verified against a live SDP cluster. The 3-replica rule is not
  met yet (sessions are in memory).
- **Secret mount mechanism** (Secrets Store CSI file mount vs SDK reads) is open; the app only needs a readable file.

## Connectors

| Connector | Reads | How | Called by |
| --- | --- | --- | --- |
| SAP SuccessFactors (OData v2) | goals (`Goal_<planId>`, `GoalPlanTemplate`), the reporting chain (`User`, `manager`) | per request, **as the signed-in person**: a self-signed SAML 2.0 bearer assertion for that user, exchanged at `/oauth/token` | the web process |
| Smartsheet (REST 2.0) | the enterprise goals sheet: outcomes, L1 initiatives, milestones | `GET /sheets/{id}/version` first (unchanged: nothing else is read), columns resolved by title (`contactOptions` dropped on arrival), paged rows of mapped columns only, so contact (owner) cells never arrive | the refresh job |
| Microsoft Graph | the team and division goals workbook in SharePoint (`.xlsx`) | app-only token, site and driveItem by path, `/content` download (302 to a pre-authenticated URL), parsed locally with openpyxl; `If-None-Match` skips unchanged files | the refresh job |

The split is deliberate (CON18): SuccessFactors is only ever read as a person, so the unattended
refresh job holds no SuccessFactors credential and never imports that connector. The web process
reads Smartsheet and Graph only from the snapshots the job writes (the `connector_snapshot` table, so every
replica sees them; in mock mode startup writes them from the fakes if missing).

**Mock by default.** Each connector runs the same client code in both modes. In mock mode its
transport is an `httpx.MockTransport` over an in-process fake (`fake.py` beside each client) that
behaves like the documented API: OData `__next` paging and `/Date(ms)/` dates, SAML signature
checks, Smartsheet's repeat-the-last-page paging and `errorCode` bodies, Graph's 302 download and
304. Mock hosts use the reserved `.invalid` domain. Tests block the network outright.

**Ping.** `npm run connectors:ping` calls every read endpoint and prints one line per HTTP call:
step, method, path, status, latency and the records in that reply (never tokens, payloads or goal
text). Writes are listed and skipped. `--only successfactors|smartsheet|graph` pings, and reads
the configuration of, that connector only. SuccessFactors acts as one person: `--as <userId>`
(required live); `--manager <userId>` lists that person's direct reports, still read as `--as`.
Exit codes: 0 all answered, 1 a step failed, 2 a configuration error. In mock mode it ends `all endpoints answered (successfactors mock, smartsheet mock,
graph mock)`.

### Going live

1. Get the credentials from Alaska (see questions below) and keep keys and certificates outside the
   repo (`secrets/` is gitignored).
2. Set the variables in `.env.example` for the process that needs them: `SF_*` for the web process,
   `SMARTSHEET_*` and `GRAPH_*` for the refresh job. Nothing loads `.env` automatically.
3. Set `<NAME>_MODE=live`. A connector goes live only when every required variable is set; if one
   is missing, startup stops and names it (fail closed). Live variables without `_MODE=live` are
   ignored.
4. Check the wire: `npm run connectors:ping -- --only smartsheet`, `-- --only graph`, and
   `-- --only successfactors --as <userId>`.
5. Run `npm run connectors:refresh` on a schedule (snapshots older than `CONNECTORS_MAX_AGE_DAYS`
   show as out of date).
6. SuccessFactors live needs sign-in: with `SF_MODE=live` the demo persona switch is refused (503)
   until SSO replaces `backend/app/identity.py`.

### Questions for Alaska

- **SuccessFactors:** API server and company ID; an OAuth client registered with our X.509
  certificate; which goal plan ids to read; is there a field for Career Runway's Initiatives (none
  is documented on `Goal_`) or a submitted date (we show `lastModified`)? Is the department the
  right grouping for team views?
- **Smartsheet:** the sheet id and region; a dedicated Viewer account and its API token; the real
  column titles (ours are assumed, override with `SMARTSHEET_COLUMN_MAP`).
- **Graph:** is the team-goals workbook really in SharePoint (the source is unconfirmed)? Site,
  library path and sheet; an app registration with `Sites.Selected` on that one site, secret or
  certificate; the real column headers.
- **Joins:** division and team names are matched as text across three systems. What are the real
  keys?

## Demo script

Six invented back-office people, switchable in the header: three individual contributors and
their three managers. This demo has no frontline roles. The People (HR) and Commercial (cargo
sales) people use **illustrative** role content that Talent hasn't approved: see
[Illustrative role families](#illustrative-role-families).

**Noor Haddad, Data Engineer (Professional stage), working on technical skills**

1. Switch to Noor, choose **Help me write goals**.
2. *Project* → *Migrating batch pipelines to streaming*.
3. *Technical skills* → *Data quality and observability* (or *AI and ML data foundations* for the
   AI version).
4. *Incident and monitoring reports*.
5. The draft is sized for Professional-stage work and includes walking teammates through the
   pattern.

**Imani Whitfield, HR Business Partner (Professional stage), working on interpersonal skills**
(illustrative role content)

1. Switch to Imani, choose **Help me write goals**.
2. *Running the day-to-day* → *Employee relations process and guidance*, *Coaching managers*,
   *People analytics requests* → **Continue**.
3. *Interpersonal skills* → *Coaching managers through hard conversations*.
4. *Pulse survey of managers*.
5. The draft is sized for Professional-stage work and includes walking teammates through the
   summary format. The role card says "Illustrative role content: not Talent-approved."

**Tamsin Delacroix, Cargo Account Manager (Professional stage), working on operational outcomes**
(illustrative role content)

1. Switch to Tamsin, choose **Help me write goals**.
2. *Running the day-to-day* → *Rate and contract renewals*, *Proposal turnaround*, *CRM hygiene*.
3. *Operational outcomes* (the suggested focus) → *Faster proposal turnaround*.
4. *Proposal turnaround*.

**Submitted goals and past periods (mock Career Runway data)**

1. Under *Submitted for 2027*, choose **Revise** on a submitted goal. The submitted goal stays
   read-only on the left; your revision is on the right, with *What changed* below it.
2. Change something and **Save revision**. The card now reads "Revision pending — update it in
   Career Runway". The submitted goal itself never changes; **Discard revision** removes yours.
3. **Help me revise** runs the coach's normal interview and can fill a revision you haven't edited
   yet. (POC limit: the coach doesn't read the submitted goal's text.)
4. Open *Past periods* (2024 to 2026, read-only) and choose **Use as a starting point**: it copies
   the goal into this period's drafts with 2027 dates, filling an untouched draft or adding one.
   Nothing is saved until **Save**.
5. At the top of *Past periods*, **Goals you've come back to** shows a goal that has stayed in your
   plans: Noor's "get better at Python and Spark", Imani's "people analytics skills" and Tamsin's
   "contract and rate negotiation", each from 2024 to 2027. Each period's version sits side by side with the shared words marked, and the
   card says it matched on wording only. **Talk it through** opens a short scripted reflection: how
   has it gone, what got in the way or what would show progress, then a next step (narrow the focus,
   add a checkpoint, try a different angle) or **Keep it as it is**. Try *Started but stalled* →
   *Project work took over* → *Narrow the focus* as Noor: **Use this draft** opens a revision of
   their submitted 2027 goal, which stays as it is. **These aren't the same goal** hides the pattern
   on this browser (Undo, or Show hidden later). Visible only to the person: never in team views.

**Ken Adeyemi (Manager, Data Engineering), Leandro Voss (Manager, HR Business Partnering) and Rafael Quinn (Manager, Sales)**

Switch to Ken, Leandro or Rafael: a section bar appears under the header with **My goals**, **Team goals** and
**Team insights**. Each is its own URL (`#/goals`, `#/team`, `#/insights`), so reload and Back work.
Noor, Imani and Tamsin see only My goals.

1. **My goals** is the same page everyone gets: their own submitted and past goals (mock), drafts
   and the coach. Leaders use their team's question set in this demo.
2. **Team goals** lists the team by group (Ken: three squads; Leandro and Rafael: one group of six each), sorted
   by name. Choose someone to read their submitted goals.
   Noor appears on Ken's team, Imani on Leandro's and Tamsin on Rafael's, marked "Demo person".
   Revise a goal as Noor, switch to Ken: Noor's view hasn't changed, because revisions and drafts
   stay private.
3. **Team insights** shows the share of people with at least one goal in each skill theme, by group.
   Ken's team is hot on *Technical — AI & data* (85%). Leandro's and Rafael's teams have six people
   each, so they show one visible column. Small numbers show "Hidden" (one marker, whatever the
   reason), and enough cells are hidden that none can be worked out, even by someone who knows the
   rules: Ken's *Role craft* row is hidden whole for that reason, and his two-person Data quality
   squad is never shown on its own. The page is labelled a concept preview, not pilot scope.

The count "You have 2 there (mock data)" counts submitted goals only: drafts and revisions don't
count toward Career Runway's three.

Also worth showing: **Try another angle** (two scripted angles per role and focus, and it says so
when it runs out), **Change my answers**, typing your own answer where the coach offers a text box (the
work detail, focus detail and measure steps; up to 90 characters, with a visible count, and longer
answers are blocked with a reason rather than cut), pasting more than 500 characters into Goal Description (Save is blocked with
the reason; nothing is truncated), and the opt-in second look after saving a goal you wrote yourself.

## Database migrations and engines

The schema is created by **Alembic migrations** (`backend/app/migrations/`), never by the web app: several
replicas starting together would race (LLD-05). The web app only *checks* at startup that the schema is at the
latest revision and refuses to run otherwise, so a pod can't serve on an out-of-date or empty database.

```bash
python -m app.migrate            # upgrade to the latest revision (run from backend/, or PYTHONPATH=backend)
python -m app.migrate check      # exit 1 unless the database is at the latest revision
python -m app.migrate current    # print the revision
```

- **On a server it runs as a Job** (or an initContainer) before the web pods roll: same image, command
  `python -m app.migrate`, same `GOAL_COACH_DB_URL` / `GOAL_COACH_DB_URL_FILE` as the web app. It is safe to run
  twice and safe to run twice at once (a SQLite write lock, an `sp_getapplock` on Azure SQL).
- **Locally and in tests** set `GOAL_COACH_AUTO_MIGRATE=1`: the app (and the jobs) then bring the schema up to date
  at startup. `npm start`, `npm run dev` and the test suite set it. It is refused when `GOAL_COACH_ENV` is anything
  but `local` or `demo`. A `var/goal-coach.db` made before migrations existed is stamped and upgraded in place.
- `0001` is the baseline (everything on `main`: drafts, revisions, the Goal_ budget, the audit log with its
  append-only protection and index, role contexts). `0002` adds the shared state below.
- **`/readyz`.** With `create_all` gone, a database nobody migrated used to be silently created at startup. Now
  startup raises ("run `python -m app.migrate`") and the process exits, so a pod on an unmigrated database never
  becomes Ready; once it is up, readiness keeps checking that the database answers.

**Engines.** SQLite for local work; **Azure SQL as the server engine** (Alaska selected it: D37 closed; ADR-009 names it too). Everything is SQLAlchemy Core and engine-neutral except
four things behind one hook, `backend/app/dialects.py`, so changing the engine touches that file only:

| Piece | SQLite | Azure SQL |
| --- | --- | --- |
| Append-only audit table | `BEFORE UPDATE/DELETE` triggers | `INSTEAD OF UPDATE/DELETE` triggers that `THROW` |
| Audit append lock (the head is read, then head + 1 written) | `BEGIN IMMEDIATE` | `sp_getapplock` (transaction-owned, exclusive) |
| Draft-link lookup (`audit.proposal_session`) | partial index on `attrs` | persisted computed column on `JSON_VALUE(attrs, '$."app.draft_id"')` plus a filtered index |
| Idempotent upsert (`connector_snapshot`, `role_contexts`) | `INSERT … ON CONFLICT DO UPDATE` | `MERGE … WITH (HOLDLOCK)` |

Azure SQL's driver is **pyodbc with Microsoft's ODBC Driver 18** (`msodbcsql18`, installed in the image from Microsoft's signed apt repo at pinned
versions by `docker/install-msodbc.sh`; pyodbc has CPython 3.14 wheels for amd64 and arm64). It is the one driver that can log in with an Entra token,
and the tests run on it too. Text columns are Unicode (`NVARCHAR`) so goal text
survives. Timestamps are naive UTC (`DATETIME2`), as SQLite returns them. Azure SQL's default collation is
case-insensitive; every key in this schema is lowercase hex or an opaque id, so that changes nothing. Point-in-time
restore for the 4-hour RPO is an Azure SQL feature to be switched on by the DBA team, not something in this code.

Locally: `pip install` gets pyodbc's wheel, which needs unixODBC to import (`brew install unixodbc` on macOS, `apt install unixodbc` on Debian). The
Microsoft driver itself can't be installed on macOS (Homebrew's Microsoft tap is untrusted), so the Azure SQL tests run in a container.

```bash
npm run test:api         # SQLite: the whole suite (the audit suite and the shared-state tests run on SQLite)
npm run test:api:mssql   # Docker: mcr.microsoft.com/azure-sql-edge:1.0.7 plus a test runner container with ODBC Driver 18
                         # (scripts/mssql-test.Dockerfile), runs the same tests with the mssql parameter on, removes both
```

**Shared state, so three replicas work.** Nothing a request needs lives in a pod's memory or disk any more:

- **Coach sessions** are rows in `coach_session` (the session as JSON, `app/coach/codec.py`) with a version number.
  A turn reads the session, runs, and writes back only if the version is unchanged: a turn that lost a race (another
  tab, another replica) gets the same 409 as before. A session started on one replica continues on a second and
  finishes on a third (`test_shared_state.py`). **This stores transcripts and free text in the database**, which the
  in-memory store never did. The text is **deleted, not just hidden**: blanked at once when the conversation's draft is
  saved or discarded (the empty row stays so the audit link still says whose session proposed it); rows idle past
  `GOAL_COACH_SESSION_TTL_HOURS` (24) are deleted whenever any session starts and by the housekeeping Job; and on a demo
  reset. **Housekeeping Job:** `python -m app.housekeeping` (`npm run housekeeping` locally), same image and settings as
  the web app, hourly as a CronJob; it also deletes expired `server_session` rows and never touches the audit log.
  Chat retention is Alaska's to decide (D74); this is the short default until then.
- **Connector snapshots** (Smartsheet, Graph) are rows in `connector_snapshot`, replaced whole by an upsert. They
  were files in `var/connectors/`, which a Job's pod could never share with the web pods.
- **`server_session`** is a generic server-side session table (opaque cookie token → row keyed by its SHA-256, idle
  and absolute timeouts, a `kind` that keeps a sign-in in progress apart from a signed-in session).

| Variable | Meaning |
| --- | --- |
| `GOAL_COACH_DB_URL` | SQLAlchemy URL; `sqlite:///…` (default, local only) or `mssql+pyodbc://user@host:1433/db?driver=ODBC+Driver+18+for+SQL+Server&Encrypt=yes`. A URL **with a password** is a secret: on a server use `GOAL_COACH_DB_URL_FILE` (a mounted secret, `secret_files.py`) and never an env value. With `GOAL_COACH_DB_AUTH=entra` the URL holds no secret, so it may be a plain setting or a ConfigMap file in any environment |
| `GOAL_COACH_DB_AUTH` | `password` (default) or `entra`: passwordless login to Azure SQL with the workload identity's token (`app/db_auth.py`): for every new connection the app asks `WorkloadIdentityCredential` (nothing else) for a token on `https://database.windows.net/.default` and passes it to ODBC as `SQL_COPT_SS_ACCESS_TOKEN`. Two layers: the URL, and the final ODBC string the driver will see (parsed with braces honoured, so it doesn't depend on how SQLAlchemy escaped anything). The URL must name `driver=ODBC Driver 18 for SQL Server` (and no other), give no option twice in any case (ODBC keywords are case-insensitive and the first one wins), and may carry only `driver`, `Encrypt`, `TrustServerCertificate=no` and a few timeout/intent options (an allow-list): a user or password, `odbc_connect` (SQLAlchemy's raw ODBC string, which can hold `UID`/`PWD`), `UID`/`PWD`/`Authentication`/`DSN` and any other key are refused, as are `Encrypt=no`, `TrustServerCertificate=yes` and a non-`mssql+pyodbc` URL. At each connection the final string is refused if it has a top-level `UID`/`PWD`/`Authentication`/`DSN`, any key twice, `Encrypt` off, `TrustServerCertificate` on, or another driver, and no token is requested for it. A plain-setting URL is accepted only if it passes that check. **Startup self-check (Azure SQL):** outside local and demo the app asks `HAS_PERMS_BY_NAME` whether its own login may UPDATE or DELETE `audit_events`; if so, production refuses to start and nonprod logs an error (the DENY in the scratch Terraform is what makes the answer 0) Connections are recycled every 30 minutes |
| `GOAL_COACH_AUTO_MIGRATE=1` | local and tests only: migrate at startup |
| `GOAL_COACH_SESSION_TTL_HOURS` | idle lifetime of a coach session (default 24) |

## Sign-in (OIDC)

Sign-in is **generic OpenID Connect through a backend-for-frontend, driven by discovery, aimed straight at
PingFederate** (LLD-01). The Python back end holds the protocol; the browser holds one cookie and nothing else.
Off unless `OIDC_MODE` is `live` or `mock`; **when it is on, the demo persona header is refused (400), in every coach
mode and every environment**, and when it is off the demo works exactly as before.

```
GET  /api/auth/login?return_to=/path   authorization code + PKCE (S256), state, nonce  ->  302 to PingFederate
GET  /api/auth/callback                code -> token endpoint (private_key_jwt) -> id_token validated -> new session
POST /api/auth/logout                  ends the server session and the SuccessFactors token cache
GET  /api/me                           { signInConfigured, authenticated, userId, name }
```

- **Tokens never reach the browser, and none is stored.** The id_token is validated (signature against the discovered
  JWKS, algorithm from an asymmetric allow-list, issuer, audience, expiry, issued-at, nonce) and dropped; the access and
  refresh tokens are dropped unread. The session row holds the user id and a display name. Provider calls go through
  one `httpx` client; errors are categories (`state`, `token`, `id_token`, `no_user_id`, `not_in_pilot`), never content.
- **Client authentication is a private-key JWT** (RFC 7523) signed with a key read from `OIDC_CLIENT_KEY_FILE`
  through the container PR's `secret_files.py`, like every other secret: the file form is the server form; a bare `OIDC_CLIENT_KEY` (the PEM text)
  is local only (warned in demo, refused in nonprod and production), and setting both is refused. `aud` is the token endpoint
  unless `OIDC_CLIENT_ASSERTION_AUDIENCE` says otherwise; `kid` from `OIDC_CLIENT_KEY_ID`.
- **The cookie** is `__Host-goal_coach_session`: `HttpOnly; Secure; SameSite=Lax; Path=/`, no `Domain`, an opaque random
  token, no expiry (a session cookie; the server enforces the timeouts). The server keeps the session in the shared
  database (`server_session`, keyed by the token's SHA-256), so any replica serves it and logout ends it everywhere.
  A sign-in in progress is a second `__Host-` cookie with the same flags, single use, 10 minutes.
- **Rotation.** The session id is new at every login: the sign-in-in-progress session is deleted, and so is any session the
  callback request arrived with (a fixed id can't be carried across the login).
- **Timeouts.** `GOAL_COACH_SESSION_IDLE_MINUTES` (default 30) and `GOAL_COACH_SESSION_ABSOLUTE_HOURS` (default 8),
  checked on every request.
- **CSRF** (sign-in configured only; without a cookie there is nothing to ride on): every state-changing request needs the
  custom header `X-Goal-Coach-CSRF` **and** an `Origin` that is the redirect URI's origin or one of
  `GOAL_COACH_ALLOWED_ORIGINS`, else 403. `src/api/client.ts` sends the header on every request.
- **Logout** (`POST`, so CSRF-protected) deletes the server session (always, whatever the provider does), calls the SuccessFactors
  provider's `end_session` for it (this replica's token cache; other replicas' entries can't be reached again once the session row
  is gone, and expire with the token), and returns the provider's RP-Initiated Logout URL: `end_session_endpoint` with `client_id`
  and `post_logout_redirect_uri` (`OIDC_POST_LOGOUT_REDIRECT_URI`). **There is no `id_token_hint`, deliberately: we don't store the
  id_token, and sending it would put a token in the browser.** The consequence: if the PingFederate SSO session isn't ended (the
  browser doesn't follow the URL, or PingFederate ignores a request without a hint), **the next sign-in may be silent**, because
  PingFederate still knows the person. Whether it accepts the hint-less request is a question for Alaska.
- **Pilot allow-list.** Who may sign in is a **mounted file**, `GOAL_COACH_PILOT_FILE` (read through `secret_files.py`: the bare `GOAL_COACH_PILOT` is local only, and both set is refused): one PeopleSoft id per line, `#` comments
  (`app/pilot.py`). Never git and never `personas.yaml`, so real ids stay out of a tracked file built for synthetic people. It is
  checked at the callback and again on every request; the file is re-read when the mount changes, so removing an id takes effect on
  that person's next request, with no deploy. A missing or malformed file stops startup; a bad reload keeps the last good list.
  **Required whenever `OIDC_MODE=live`.** Chosen over a database table because it is Alaska-owned data that would otherwise need a
  write path, an admin tool and an audit trail of its own, and because a mounted file is how Alaska-supplied values already reach the
  app. `personas.yaml` (synthetic people) counts **only in local and demo** (`GOAL_COACH_ENV`); anywhere else a persona id signs in
  only if the pilot file lists it, and then gets a **generic profile** (their first name from the name claim; no role title, step,
  division or manager) rather than the synthetic persona's data. The role family and stage for a real person come from SuccessFactors
  once that is wired into the profile (an Alaska decision); until then the coach uses the default role family's questions.
- **Admin kill switch, off by default.** `GET` / `POST /api/admin/coach-mode {"mode": "live"|"scripted"|"coach_off"}` and the
  **Admin** screen (`#/admin`) exist **only if `GOAL_COACH_ADMIN_GROUP` is set** (otherwise 404: the route isn't mounted, and
  `/api/me` says `admin: false`). They need a session, membership of that PingFederate group (read from the claim
  `OIDC_GROUPS_CLAIM`, default `groups`, at sign-in and kept as a yes/no), and on POST the CSRF header and Origin. An admin can turn
  the coach **off** (`coach_off`) and back **on** (`scripted`, or `live` only if `GOAL_COACH_MODE=live` configured it, else 409). An
  admin can never set or clear the operator's whole-app `off` (422 / 409). Every change writes the same `coach_mode_changed` audit
  event in the same transaction; the operator label is `sso-` plus 8 hex digits of a hash of the user id, so the audit log still
  holds no user id. Group changes take effect at the next sign-in. The CLI stays as the operator's break-glass.
- **The signed-in id reaches SuccessFactors.** The user-id claim (`OIDC_USER_ID_CLAIM`, the PeopleSoft id) becomes the
  `SfSession` the SuccessFactors connector gets, so the `saml-keyvault` flow asserts that person (and the cache is keyed by
  that person and this sign-in) instead of the demo's stub. Someone not on the pilot allow-list is refused at sign-in (`not_in_pilot`).
- **Per-user rate limits** (sign-in configured): `GOAL_COACH_RATE_API_PER_MINUTE` (default 300) for every route and
  `GOAL_COACH_RATE_COACH_PER_MINUTE` (default 30) for coach sessions and turns, `0` = off. They are counted in the shared
  database (`rate_hit`), not per pod, and answer 429 with `Retry-After`; the housekeeping Job deletes old counters.
- **Logs.** The callback's query string (the code and state) is redacted from uvicorn's access log. A logging filter
  (`app/logguard.py`, on the loggers and on the root handlers, so child loggers and a DEBUG level don't get around it) drops the query
  from httpx's request lines (a SuccessFactors read puts the person's id there) and drops `signxml` and `httpcore` records below
  WARNING (signxml prints every SAML assertion, NameID included). `tests/test_logguard.py` forces those loggers to DEBUG and shows the
  id never appears, and that the same run leaks it without the filter. `tests/test_signin_canary.py` watches logs, spans, stdout, stderr and audit rows for every token, code,
  verifier, state, nonce, client assertion, session id and claim, with negative controls.
- **Local development without a provider:** `OIDC_MODE=mock` (refused unless `GOAL_COACH_ENV` is `local` or `demo`) runs an
  in-process provider under `/api/mock-idp/` with no network: set `OIDC_REDIRECT_URI=http://127.0.0.1:8000/api/auth/callback`
  and `OIDC_USER_ID_CLAIM=employee_id`, open `/api/auth/login`, pick a person. `npm run dev` proxies `/api`, so use `npm start`
  (one origin) to try the cookie flow.

**APIM (D66, still open).** Cookie or JWT from the browser decides what APIM can do. This app builds the cookie session in
the app. With a cookie, APIM can't `validate-jwt` a browser request (there is no bearer token), so its job on this route
becomes rate limits, IP restriction and subscription checks; the per-user limits above stay in the app either way.

### Alaska values needed (to turn sign-in on in non-prod)

| Value | From | Used as |
| --- | --- | --- |
| PingFederate issuer URL (discovery is `<issuer>/.well-known/openid-configuration`) | ITS Identity Platforms, via Kerry Bremer | `OIDC_ISSUER` |
| The OIDC client registration: client id; our redirect URI(s) registered; the client authentication method set to private_key_jwt with our public key or JWKS; the registered key id | the ServiceNow ticket to the identity team (no owner yet) | `OIDC_CLIENT_ID`, `OIDC_REDIRECT_URI`, `OIDC_CLIENT_KEY_ID`; the private key itself is a mounted file, `OIDC_CLIENT_KEY_FILE` |
| The claim that carries the PeopleSoft / SuccessFactors user id, and confirmation PingFederate emits it (D33) | ITS Identity Platforms | `OIDC_USER_ID_CLAIM` |
| Scopes the claim needs; the id_token signing algorithm; which `aud` PingFederate expects on the client assertion | ITS Identity Platforms | `OIDC_SCOPES`, `OIDC_ID_TOKEN_ALGS`, `OIDC_CLIENT_ASSERTION_AUDIENCE` |
| Whether PingFederate's `end_session_endpoint` accepts a request without `id_token_hint` | ITS Identity Platforms | logout |
| Cookie or JWT from the browser (D66) | David Walters / APIM | what APIM does on `/api` |
| The Azure SQL server, database and how workloads log in (D37 is closed: Azure SQL; Entra-only login is the follow-up) | DBA team, via Kerry Bremer | `GOAL_COACH_DB_URL_FILE` |
| The pilot allow-list: the PeopleSoft ids of the pilot users (D8), and who maintains it and how it is mounted (Key Vault CSI file or a Kubernetes Secret) | the pilot list owners; SDP for the mount | `GOAL_COACH_PILOT_FILE` (a path) |
| The admin group's name in PingFederate, the claim that carries groups, and the scope that returns it (needed for the admin kill switch screen) | ITS Identity Platforms; Security | `GOAL_COACH_ADMIN_GROUP`, `OIDC_GROUPS_CLAIM`, `OIDC_SCOPES` |

## Kill switch

One database row, `coach_mode` = `live` | `scripted` | `coach_off` | `off` (table `coach_control`), **read on every request through a
15-30 s cache** (`GOAL_COACH_MODE_CACHE_SECONDS`, default 20, at most 30), so every replica follows a flip within that window with no
restart and no redeploy. It is a row and not a ConfigMap on purpose: flipping it must not need a deploy. (LLD-05 says not to build a
settings table because configuration is GitOps; this row changes only through the admin screen and the CLI below, each of which leaves
an audit event.)

| Mode | Who sets it | What the app does |
| --- | --- | --- |
| `live` | admin, operator | The live coach (Claude on Foundry), **if** `GOAL_COACH_MODE=live` configured it. A row can turn things down, never up past the configuration. |
| `scripted` | admin, operator | The deterministic coach: no model call, and a scripted session start makes no SuccessFactors read. A conversation begun live carries on scripted. |
| `coach_off` | admin, operator | **Nobody can use the coach and no model call is possible.** `POST /api/coach/sessions` and every turn answer **503** ("The goal coach is turned off by an administrator…"), ahead of identity and the handler; the live model client also asks the switch before every call and refuses (a second gate, so a route that forgot the first still can't reach the model). The coach buttons are replaced by a note. My goals, drafts, past periods and the team views keep working. |
| `off` | operator only | Every `/api` route except `/api/health` answers **503 with a maintenance message**, before any code that could call SuccessFactors or a model runs. |

- **Fail-safe.** If the row can't be read (database error, a value that isn't one of the four), the answer is `scripted`: never `live`.
  A failed read is cached for 5 s. No row at all means "follow `GOAL_COACH_MODE`", so a new install behaves as before until the first flip.
- **Rolling the app back** past migration `0004` while the row says `coach_off`: the older code doesn't know the value and serves
  `scripted`. Set `scripted` or `off` first.
- **Runbook: an admin (the normal path).**
  1. Sign in as a member of `GOAL_COACH_ADMIN_GROUP` and open **Admin** (`#/admin`). It shows what is served now and when it last changed.
  2. Pick **Off** and confirm. This replica follows at once, the others within one cache window (up to 30 s).
  3. To restore, pick **On – scripted** or **On – AI coach** (shown only if the deployment is configured for it).
- **Runbook: an operator (break-glass, and the only way to set or clear `off`).**
  1. A Job, or `kubectl exec` into a web pod: `python -m app.coach_mode set <live|scripted|coach_off|off> --operator <label>`.
     The label is a short token (letters, digits, `.`, `_`, `-`, 32 at most), not a name taken from a directory.
     `python -m app.coach_mode show` prints the current value. Locally: `npm run coach:mode -- set coach_off --operator me`.
  2. Wait one cache window (up to 30 s). `GET /api/health` reports what a replica is serving (`claude_live`, `scripted_stub`, `coach_off`, `off`).
- **Audit trail (both paths).** `npm run audit:export -- --from <ts> --to <ts>` shows a `coach_mode_changed` row with the operator label,
  `app.coach_mode_from` and `app.coach_mode_to` and nothing else. The flip and its audit row commit in one transaction: if the row
  can't be written, the flip doesn't happen.
- **Try it locally.** `OIDC_MODE=mock GOAL_COACH_ADMIN_GROUP=goal-coach-admins` (plus the mock sign-in settings above) and `npm start`:
  the mock provider's picker offers each person **as admin**. `backend/tests/test_admin_killswitch.py` is the automated version: off
  and on with no deployment, every coach route 503 for everyone (the admin too), no model request while off, the model gate on its own,
  the rest of the app still up, the audit rows.
- **Job shape.** One-shot, same image and the same `GOAL_COACH_DB_URL_FILE` as the web pods, `command: ["python", "-m", "app.coach_mode", "set", "off", "--operator", "oncall"]`,
  `restartPolicy: Never`. Whether SDP's microservice file can declare an on-demand Job is open (LLD-04).
- **Open with Alaska:** whether a database row flipped by a Job is an acceptable form for G-27 (ask Emily Ganyo, Angela May and a Security approver).

## Audit log

An append-only audit event log (EU AI Act Art 12) records metadata about each session, turn, model
call and draft decision: never goal text, coaching text, a prompt or a completion, and no user id. It
is the **logging capability now; the record of record once shipped to the D70 destination (SIEM)**,
and it is **built as if high-risk under Annex III 4(b), pending Legal**. Access is the CLI only:
`npm run audit:verify -- --anchor <platform log>` and `npm run audit:export -- --from <ts> --to <ts>`.
Retention is a setting (`AUDIT_RETENTION_MONTHS`, minimum 6) with no deletion job: how long to keep it
is Alaska Data Privacy's decision, along with whether the session-to-person link is kept as long as
the log or for less. Details: [backend/README.md](backend/README.md#audit-event-log-eu-ai-act-art-12).

## Illustrative role families

The demo has three role families (the keys of `role_profiles` in `agent_config.yaml`):
`data-engineering` (Noor, Ken) and two **illustrative** back-office families, `people-hr`
(Imani, Leandro: an HR business partner and their manager) and `commercial-sales` (Tamsin, Rafael:
a cargo account manager and their manager).

**The `people-hr` and `commercial-sales` content is not Talent-approved.** It was drafted from
Alaska's career framework and Guide to Writing SMART Goals (`fixtures/`), to show how the coach
adapts to a role. It is neutral and suggest-only: no ratings, no pay. The role card says
"Illustrative role content: not Talent-approved." (the persona's `illustrative_note`), the YAML
blocks are marked `ILLUSTRATIVE`, and **Talent should review it before any Alaska-facing demo**:
the questions and chips, the role vocabulary and banned terms (`excluded_patterns`), the sizing text
(`stages.*.sizing_why`), the goal templates and the reflection follow-ups. The people, goals and
teams for these families in the mock SuccessFactors data are invented.

The HR personas (Imani, Leandro) have **no Smartsheet initiative in grounding**: the mock enterprise
plan has no People initiative (its only People row is the deliberate circular-reference one), so
their goals' link comes from the family's own initiatives list, not from the plan.

The commercial-sales measures carry no revenue target: the revenue and volume measure says the
figure is "at a level agreed with" the manager, because setting targets is the manager's, and
compensation is out of scope (CON23). The `people-hr` banned terms include case, grievance and
investigation, so goal text that other employees' managers can read doesn't carry ER case detail.

There are no frontline roles in this demo: no flight attendants, gate agents or ramp roles.
`backend/tests/test_back_office_only.py` fails if one is reintroduced into the personas, the
fixtures or `agent_config.yaml`.

## Adding personas (no code)

The people the app can act as live in [`backend/app/coach/personas.yaml`](backend/app/coach/personas.yaml),
not in Python. To add one, copy a block, change the values, restart the server (`npm run dev` or
`npm start`) and run `npm run test:api`.

**Personas must be synthetic: invented names, roles and teams, never a real employee.**
A persona's `id` doubles as a demo identity (the `X-Demo-Persona` header), so every persona added to
the file also becomes a selectable demo user.

```yaml
  - id: priya                       # unique; lowercase letters, digits, "-"
    first_name: Priya
    last_name: Raman
    initials: PR
    role_title: HR Business Partner
    role_family: people-hr          # a key of role_profiles in agent_config.yaml
    career_step: P1                 # role card only; the coach never says it
    career_stage: PROFESSIONAL      # a key of stages in agent_config.yaml
    division: People
    team: HR business partnering
    base: Portland (PDX)
    manager: { persona: leandro, first_name: Leandro, last_name: Voss, title: "Manager, HR Business Partnering" }
    illustrative_note: "Illustrative role content: not Talent-approved."  # or null; a sentence for the role card
```

| Field | Type or vocabulary | Scripted coach | Live coach | Role card / team views |
|---|---|---|---|---|
| `id` | unique `[a-z0-9-]`; the demo header value | yes | yes | yes |
| `first_name`, `last_name`, `initials` | text | first name | first name | yes |
| `role_title` | text | no | yes | yes |
| `role_family` | key of `role_profiles` in `agent_config.yaml` | yes | yes | no |
| `career_stage` | key of `stages` (`CORE`, `PROFESSIONAL`, `ADVANCED_PROFESSIONAL`, `LEADERSHIP`, `SENIOR_LEADERSHIP`) | yes | yes | yes |
| `career_step` | a letter and a number, like `C3` | no | no | role card only |
| `division`, `team` | text | team goals | yes | yes |
| `base` | text | no | no | role card |
| `manager` (`first_name`, `last_name`, `title`) | text | first name | first name | role card |
| `manager.persona` | optional id of another persona in the file | no | no | checks the manager is who you say |
| `illustrative_note` | text or `null` (required, so "none" is written down) | no | no | role card |

**Which mode needs which fields.** Both coaches need `role_family`, because the live coach also
reads the role's question vocabulary and its banned role words from `role_profiles`; a persona
with no family would give the live coach nothing to check its output against. So there are no
live-only personas: every persona names an existing family. Beyond that, the live coach needs
only the role title, stage, division, team and the manager's first name.

**A 50-output study varies individuals, not role families.** Pick an existing `role_family`
(today `data-engineering`, `people-hr` or `commercial-sales`) and vary the other fields. The demo
opens as `noor`, who must stay in the file; the order of the file doesn't matter.

**Manager views.** A new persona who is a manager gets an empty team view until mock
SuccessFactors fixtures exist for them. Fixtures are code, so an empty team isn't a bug. `manager` is what the persona's own screens show. Who actually sees a team in
`/api/team` is decided by SuccessFactors (the mock's fixtures today), not by this file, so a new
persona gets a team view only when that data gives them direct reports.

**Adding a role family.** Pick an existing role_family. A new family touches role_profiles, goal_templates, stages.*.sizing_why and reflection.*, so ask first. The families are the keys of `role_profiles` in `agent_config.yaml`.
A new one needs an entry in each of `role_profiles`, `goal_templates`, `stages.*.sizing_why`,
`reflection.follow_ups`, `reflection.next_options` and `reflection.next_steps`; startup says
which is missing. See [backend/README.md](backend/README.md#editing-the-coach-appcoachagent_configyaml).

**How mistakes are reported.** The file is checked once, at startup. A mistake stops startup with
a message naming the file, the persona id and the key, for example:

```
personas.yaml is not valid:
  persona 'priya', career_stage: 'CORE2' is not a stage; use one of ['CORE', 'PROFESSIONAL', ...]
  persona 'priya', id: duplicate id (ids must be unique)
  persona 'priya', manager.persona: 'zed' is not a persona id in this file; use one of [...]
  persona 'priya', last_name: Field required
```

Checked: unique ids, `role_family` and `career_stage` exist, `manager.persona` resolves and
matches, no missing, misspelled or extra keys, and no duplicate YAML keys.

**Converting the design fixtures.** The 32 design-fixture personas (in the design vault,
`Design/Fixtures/personas.json`) have a similar shape and could be converted into this file. They
are not imported here.

## Rules the product keeps

- **No model calls.** The coach is scripted and says so in the header strip, the dialog and every
  draft. The browser calls only its own origin (fonts are self-hosted, see below).
- **Connectors are mock until configured, and fail closed.** In mock mode the back end makes no
  outbound calls; a connector goes live only with `<NAME>_MODE=live` and every required variable
  set. Mock sources say so in the footer's sources strip and on every chip.
- **Saved here is not filed.** Nothing claims a goal is in Career Runway; the person still enters it there.
  A revision of a submitted goal is saved here only; the person updates the goal in Career Runway.
- **Submitted goals are mock and read-only.** They come through the SuccessFactors connector's
  read-only adapter (no write method), are never stored in the database, and are labelled "Mock
  Career Runway data". SuccessFactors has no Initiatives field or submitted date, so a submitted
  goal shows "Not provided by SuccessFactors" and "Last changed".
- **Nothing applies until accepted.** The coach only proposes. "Use this draft" fills a goal only if
  it is completely untouched; otherwise it adds a new goal. It never overwrites, never goes past five
  goals, and never saves.
- **No SMART score.** Alaska's guide says not every goal needs all five elements. The app observes, it
  never scores, blocks or badges.
- **Stage, never step.** Sizing talks about career stage (Core, Professional, ...), never a step like C3.
- **Exact labels.** Category, Initiative and Status options are Career Runway's exact text; limits are
  500 (Goal Description) and 1000 (Measure of Success), enforced in the UI and again by the API; both
  fields carry the Legal Scan note.
- **Team views are for support, not assessment** (FR33, CON15). They read submitted goals only,
  never drafts or revisions, and no response says who used the app or the coach. Heatmap cells from
  fewer than 5 people are hidden, plus enough others that no hidden cell can be worked out from the
  row, even knowing the rules; skill-theme tags stay inside the aggregation and are never shown per
  person. This is defence in depth: a leader can already read each person's submitted goals in Team
  goals. It matters for future roll-ups beyond a leader's own team (the talent team, FR28).
  Leaders read; they never edit someone else's goals, and there are no comments (storing free text
  about a person is out).
- **People are illustrative.** Noor, Ken, Imani, Leandro, Tamsin, Rafael and their teams are
  invented. The demo is back-office only: it has no frontline roles. The `people-hr` and
  `commercial-sales` role content is drafted, not Talent-approved, and the role card says so.
  Identity is a demo header (`X-Demo-Persona`), not sign-in.

## Where things live

```
backend/app/connectors/  SuccessFactors, Smartsheet and Graph: each a client, a fake and its
                     invented data (fixtures/); config (mock unless live), the refresh job,
                     snapshots, ping, grounding
backend/app/careerrunway/  the read-only Career Runway protocol (implemented by the SuccessFactors
                     connector's adapter)
backend/app/team/    team views: skill themes and their mock tags (themes.py,
                     mock-goal-themes.json), the heatmap and its suppression (insights.py)
backend/app/coach/   the scripted coach: reference data (read from fixtures/), personas, role
                     profiles, draft templates, stage sizing, SMART observations, state machine,
                     and the "Talk it through" reflection (reflection.py, reflection_drafts.py)
backend/app/patterns/ goals a person has come back to across periods (recurring.py): wording-only
                     matching, explained by the shared words
backend/app/         FastAPI app (web.py), routes and schemas (api/), drafts and revisions in
                     SQLite (db.py, drafts.py, revisions.py), stub identity (identity.py)
backend/tests/       pytest: coach logic, both default drafts pinned by exact text, the HTTP API
src/api/             the API's JSON types and the fetch client (same-origin /api only)
src/lib/             DOM-free UI helpers: goal form rules, applying a draft, progress, prefs,
                     hash routes, heatmap display rules
src/hooks/           React state: drafts via the API, the coach session, text reveal
src/components/      UI (native <dialog> for the coach)
src/styles/          main.scss: WCSS + Auro tokens (no local colour, size or type values)
tests/               node:test for src/lib and the UI's copy of the picklists
fixtures/            verbatim Alaska fixtures, read by the back end at runtime
scripts/dev.mjs      starts the API, waits for it, then starts Vite
```

How this maps to LLD-03: the coach routes (`/api/coach/sessions/...`) stand in for
`/drafts/:id/assist` (a coach session isn't tied to one draft, because a draft can become a new
goal); drafts are saved with `PUT` (upsert) rather than `PATCH`; the persona header stands in for
`/me` and the SSO session cookie. The schema is created on startup, a POC exception to LLD-05's
migrations rule.

Known POC limits, deliberately not handled: **Help me revise** runs the normal interview and
doesn't read the submitted goal's text; recurring goals are matched on wording only (paraphrases are
missed, and thresholds were tuned on the mock data), and hidden patterns are remembered per browser; leaders' coach uses their team's question set (no
leader-specific prompts yet); skill themes are mock tags (Career Runway records none); heatmap cells
where everyone or no one in a group has a theme are shown (a dominance rule is a DPIA question), and
suppression is checked row by row, not across rows; coach sessions have no cap per person (they expire after
24 idle hours), `scripts/dev.mjs` accepts any server
already answering on :8000 and can report a non-zero exit on Ctrl-C, the npm scripts use POSIX shell
syntax (`${PYTHON:-python3}`), and CI runs on every push and pull request without narrowed
`permissions`.

Connector limits, also deliberate for now:
- **Ids in URLs.** Team and goal routes accept refs matching `[A-Za-z0-9-]{1,64}`, but a
  SuccessFactors `userId` may also contain `.`, `_` or `@` (and tenants that sign in with
  `use_email` use email addresses). The demo's ids fit; real ones may not. Widening the route
  pattern, or mapping userIds to opaque refs, is a decision for when SSO lands.
- **Whose drafts.** Drafts and revisions are keyed by the demo persona id, which equals the
  SuccessFactors `userId` only in the mock. With SSO they should be keyed by the signed-in
  person's id from the identity layer.

## Fixture provenance

Career Runway fields, categories, statuses and initiatives were confirmed against the live form
(2026-10-28). SMART definitions, action verbs and measurement vocabulary are quoted from Alaska's
*Guide to Writing SMART Goals* (2026-11-04). Career stages are quoted from the career map framework
(2026-10-29). This content is real and not sensitive; only the people are invented.

## Design system and fonts

The frontend follows Auro, Alaska's design system, at level AA: design tokens, WCSS and Auro SVG icons, one
light theme (`docs/auro/MAPPING.md` has the token mapping and every value Auro has no token for). No web font
loads: Auro's font stack falls back to system sans, so the browser makes no request outside this origin. Alaska's
AS Circular is a commercially licensed font; `public/fonts/as-circular.css` and the CSP `font-src` host are the
one switch, waiting on Alaska's licence answer (expect some layout shift when it goes on).
