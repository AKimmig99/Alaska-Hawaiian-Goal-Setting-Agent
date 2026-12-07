# Goal Coach back end

FastAPI, the scripted coach and the connectors. The product overview is in the top-level
[README.md](../README.md); the rules are in [CLAUDE.md](../CLAUDE.md).

## Editing the coach: `app/coach/agent_config.yaml`

Everything the coach says, asks, offers and drafts, and the shapes of its API, are in one file:
[`app/coach/agent_config.yaml`](app/coach/agent_config.yaml). The Python only runs the
conversation. The comments at the top of each section say what the keys mean and which
`{placeholders}` the text there can use.

| Section | What it holds |
|---|---|
| `limits`, `pace` | The free-text and multi-select limits, and how long the coach "thinks" |
| `goal_coach` | The goal coach's steps, messages, categories and draft wording |
| `stages`, `stage_text` | Career stage names and the sizing note (stage only, never step) |
| `smart` | The SMART observation notes |
| `role_profiles` | Per role family: questions, answer chips, phrases, measures, initiatives |
| `goal_templates` | The goal drafts, per role family and focus area (two variants each) |
| `reflection` | "Talk it through": messages, answers, follow-ups, next steps |
| `io` | The coach API's request models, its commands (events) and its response shapes |

To make an edit:

1. Edit the file and save it.
2. Restart the server (`npm run dev` or `npm start`). The file is read once, at startup. If a key
   is missing or misspelled, a value has the wrong type, sections don't line up (say, a focus area
   with no template), or a text uses a placeholder it can't take, startup stops with a message
   naming the key, for example:
   `agent_config.yaml is not valid: goal_coach.messages.wrapped: Field required`.
3. Run `npm run test:api`. The tests walk every scripted path and check the product rules: no
   score or step, exact Career Runway labels, the stage note true of every draft, words a role
   must never see. `test_goal_drafts.py` pins the two default drafts by exact string, so changing
   those two templates means updating that test too.

What an edit can't do on its own:

- **Steps and commands.** The names in `goal_coach.steps`, `reflection.steps` and `io.events`
  are fixed by the state machines; startup refuses a change. Their wording, limits and fields can
  change.
- **Response shapes.** `io.responses` describes what the API returns. The JSON is built in
  `app/api/schemas.py`, and `tests/test_agent_config.py` checks it against these shapes, so a
  field added in one place and not the other fails the tests. The browser's copy of the shapes
  is `src/api/types.ts`: change it too.
- **Request models** are built from `io.requests` and `io.events`, so a changed limit (say,
  `text.max_length`) applies on the next start.

The checks themselves are in `app/coach/agent_config.py`.

## Values needed from Alaska (SuccessFactors)

SuccessFactors stays mock until these arrive. With `SF_MODE=live`, startup stops and names any
that are missing (`app/connectors/config.py`); mock mode doesn't read them. All are in
[`.env.example`](../.env.example).

- `SF_API_BASE_URL`: the API server for Alaska's data center. Alaska's `hcm-us30-preview` UI
  host has no matching API host in SAP's 2H 2026 table.
- `SF_COMPANY_ID`: the tenant's company id.
- `SF_CLIENT_ID`, `SF_SAML_CERT_PATH`: the OAuth client registered in SuccessFactors, and the public
  certificate it trusts. The signing key is in Key Vault (`SF_TOKEN_FLOW=saml-keyvault`,
  `SF_KEYVAULT_KEY_ID`); see [`docs/sf-auth/README.md`](../docs/sf-auth/README.md). It does not
  fix R98.
- `SF_TOKEN_FLOW=ias` (the default) instead needs `SF_IAS_URL`, `SF_IAS_CLIENT_ID`, `SF_IAS_PRIVATE_KEY_PATH` (a private key file, never a
  secret) and `SF_IAS_DEPENDENCY_NAME`, and none of the SAML settings; see [`docs/sf-auth/ias.md`](../docs/sf-auth/ias.md).
  `npm run sf:poc` proves it on the preview tenant ([`app/sfpoc/README.md`](app/sfpoc/README.md)).
- `SF_SAML_ISSUER` and `SF_SAML_AUDIENCE`: SAP's guide contradicts itself on both (p.26-27 vs
  p.259), so neither has a live default. Verify in the test instance.
- `SF_PLAN_YEARS`: which goal plans to read and the plan year of each, e.g. `7:2027,6:2026`.
  Plans aren't calendar years (the 2027 plan opens on 1 September 2026), so live never works out
  a year from a plan's dates.
- `SF_INITIATIVES_PROPERTY`: the `Goal_` property that holds Initiatives, or `none`. SAP
  documents no such property; until Alaska names one, filed goals show no initiatives.

## Claude on Microsoft Foundry: testing the key

`app/llm.py` holds the Foundry client (the official `anthropic` SDK's `AnthropicFoundry`) and its
settings. To check a key:

1. In the repo's `.env` (gitignored, never committed), set `ANTHROPIC_FOUNDRY_API_KEY` and either
   `ANTHROPIC_FOUNDRY_RESOURCE` (the resource name) or `ANTHROPIC_FOUNDRY_BASE_URL`. Optional:
   `GOAL_COACH_LLM_DEPLOYMENT` (the Foundry deployment name, default `claude-opus-5-5`),
   `GOAL_COACH_LLM_EFFORT` (default `low`) and `GOAL_COACH_LLM_TIMEOUT_S` (default 20). See
   `.env.example`.
2. Run `npm run llm:ping`. It sends one synthetic prompt ("Reply with the single word: pong") to
   the deployment and prints one line: the reply, `stop_reason` and token counts, or a plain
   reason it failed (bad key, wrong deployment, rate limit, refusal). It never prints the key.
   Variables already set in the shell win over `.env`.

## The live Claude coach (`GOAL_COACH_MODE=live`)

**Off by default.** `GOAL_COACH_MODE=scripted` (the default) runs the scripted coach and makes no
model calls; nothing below runs. `GOAL_COACH_MODE=live` runs Claude through the same `GoalCoach`
seam, the same routes and the same screen: every turn is a question with exactly four options and
the box to type your own answer, plus the draft card when there is a draft. The UI labels it as AI
(the coach badge, the header and the draft card). The "Talk it through" reflection stays scripted.

Note: `15 - Build Guidance` says the POC makes no model calls and that personal or team API keys
aren't on Alaska's approved stack. Keep live mode off for Alaska-facing demos until that's agreed.

### The files to edit (no code needed)

| File | What it is |
|---|---|
| `app/coach/live/instructions.md` | The system prompt: the interview, the reply rules, the scope rules and the out-of-scope wording, the neutral register |
| `app/coach/live/input.schema.json` | What each turn sends: the person's role and career stage, the plan year, the current step, the role's vocabulary, Career Runway's labels, the conversation so far and what the person just did |
| `app/coach/live/output.schema.json` | The one reply structure the model must return every turn (below) |
| `agent_config.yaml`, section `live_coach` | The words around it: the re-ask line, the typing placeholder, the AI provenance line on drafts |

The files are read and checked at startup in live mode (`app/coach/live/files.py`): each schema
becomes a Pydantic model, so editing a file is enough. Startup stops, naming the file and key, if a
schema stops lining up with the code: the interview steps, the reply kinds, Career Runway's exact
labels, or `options` without equal `minItems`/`maxItems` (the fixed option count, 4). Write the
schemas in the structured-outputs subset: every object has `additionalProperties: false` and lists
every property in `required` (make an optional one nullable with `anyOf` and `null`). Limits the API
can't enforce, such as `minItems` and `maxLength`, are still enforced in code.

### The reply structure

| Field | Shown as |
|---|---|
| `kind` | `question`, `answer_then_question` (a goal-setting question answered, then the step again), `out_of_scope` (a neutral redirect, then the step again) or `draft` |
| `message` | A coach line before the question: the answer, the redirect, or one line introducing a draft (empty for a plain question) |
| `question` | The coach's question, and the question above the options |
| `options` | Exactly four quick replies (`o1`-`o4`); typing your own answer is always allowed, up to 90 characters |
| `step` | The progress bar's step (`workType` ... `draft`) |
| `draft` | The draft card (Goal Description, Measure of Success, Category, Initiatives), labelled "AI-generated draft (Claude, demo)" |
| `scope_reason` | Which kind of out-of-scope request it was; logged as a category only |

### When a turn can't be used

Before the reply is validated, its options are tidied:

1. repeats are dropped (ignoring case and spacing);
2. "other", "something else" and "type your own" chips are dropped (typing is always allowed);
3. the first four are kept.

Fewer than four left is an invalid reply. The reply is then validated against the schema (lengths,
exact labels).
An answer or a redirect must have a `message` and stay on the current step. The reply is then
checked for:

- any career step token (DR20). Benign uses pass: "P1 incidents", "Fix P1/P2 incidents", "the P1
  SLA", "L3 on-call", "an L2 support role".
- a score out of five, such as "4 out of 5" or "a 4/5" (CON19). Dates pass: "by", "on", "before",
  "due", "until" or "in" followed by N/N, such as "check in 2/5 and 4/5".
- the role's excluded words.

On an invalid reply, a refusal, `max_tokens`, a timeout or an API error, the person still gets a
whole turn:

- If the last turn was scripted, the scripted coach answers that step.
- After a live turn, the first failure shows the last question again with the `live_coach.reask`
  line.
- Two failures in a row, on either path, stop the model calls for the rest of the interview, and
  the scripted coach takes over. The coach badge then reads scripted, and "Start over" tries the
  model again.
  - If the model was down from the start, the scripted interview simply carries on.
  - Every handover shows the `live_coach.handover` note, and the header and the coach badge then
    say scripted.
  - Mid-interview, the scripted coach starts from its first question and adds
    `live_coach.scripted_restart`: the live answers are free text and don't map onto the scripted
    chips.
  - At a live draft, the draft stays on screen (`live_coach.handover_draft`), and the draft card
    works as usual. "Use this draft" fills the goal editor, where Save saves it. "Try another
    angle" doesn't call the model; it adds the `live_coach.no_new_draft` note and keeps the draft.
    "Change my answers" starts the scripted questions from the first one. "Start over" tries the
    model again.

The reason is logged as a category (`goal_coach.live`), never with anything the person typed.
Output-guard hits are logged by rule: `guard_step`, `guard_out_of_five` or `guard_role_term`.

The SDK doesn't retry, so `GOAL_COACH_LLM_TIMEOUT_S` (default 20 s) is the whole wait for one turn.
Two failed turns in a row hand over, so the longest wait before the scripted coach takes over is
2 × 20 s = 40 s, whether the model fails mid-interview or is down from the first turn.

### Trying it

```bash
# .env: ANTHROPIC_FOUNDRY_API_KEY, ANTHROPIC_FOUNDRY_RESOURCE (or _BASE_URL), optionally
# GOAL_COACH_LLM_DEPLOYMENT / GOAL_COACH_LLM_EFFORT
npm run llm:ping                      # the key works
npm run llm:eval                      # canned turns against the real model, pass/fail per turn
set -a; source .env; set +a           # the server reads only the shell's environment
GOAL_COACH_MODE=live npm run dev      # then open the coach in the app
```

`npm run llm:eval` runs 11 cases:

- a normal turn;
- two goal-setting questions;
- six out-of-scope requests: rating, coding, pay, an employment decision, someone else's goals and
  chit-chat;
- an injection attempt;
- a back-and-forth that must reach a draft.

Each turn passes only if:

- the model answered, without a fallback;
- the reply fits the schema, with four options and the box to type;
- its kind is the one the case expects;
- it stays neutral and doesn't repeat the instructions or score out of five.

It ends with the turns counted by outcome: `live`, or each fallback reason (`invalid_output`,
`refusal_<category>`, `timeout`, `rate_limited`, `api_error_<status>`, `connection`,
`stop_<reason>`, and each guard rule). That gives a rate, not just pass or fail. It
makes real model calls; the tests never run it (they mock the HTTP layer).

## Telemetry and G-12

G-12 (D0.4 Guardrails) says goal text, coaching text and manager feedback never come to rest in a
logging store. Alaska's platform can't filter logs, so the app never emits the content in the first
place. Telemetry is built on an allow-list, which fails closed, not on redaction, which fails open.

**Off by default.** `TELEMETRY_EXPORTER=none` (the default) means OpenTelemetry isn't initialised
and nothing is emitted. `TELEMETRY_EXPORTER=console` prints metadata-only spans to stdout.
`TELEMETRY_EXPORTER=otlp` sends the same spans to Langfuse (below).
`TELEMETRY_ENVIRONMENT` (default `local`) names the `deployment.environment`.

**What is emitted** (`app/telemetry/allowlist.yaml` is the full list, with a rule per key):

- `coach.turn`, one per coach event, in scripted and live mode:
  - a random session id made for telemetry only (not derived from anything, no user id);
  - turn index, mode, coach, event type, step, whether the session changed;
  - reply kind, scope category, fallback reason, guard rule, handover flag;
  - `app.prompt_version`, a SHA-256 over `instructions.md`, both schemas and `agent_config.yaml`;
  - duration, and `error.type` on an error.
- `gen_ai.chat`, one per model call in live mode:
  - operation, provider, request and response model;
  - input, output and cache tokens;
  - finish reason, effort, duration, and `error.type`, a class name from a fixed set.

Never a prompt, a completion, a goal, an answer, a persona field or an exception message.

**How it holds:**

- `app/telemetry/` builds a private `TracerProvider` and never registers it globally. Any library
  using the OpenTelemetry API stays on the no-op provider.
- The resource is built directly: `service.name`, `service.version` and `deployment.environment`.
  `OTEL_RESOURCE_ATTRIBUTES` and the resource detectors are ignored.
- `telemetry.span()` is the only way the app makes a span. It never records exceptions and never
  sets a status description. Any value that fails the allow-list is left out.
- An export-time filter, `AllowListProcessor`, checks every finished span against the same
  allow-list and drops it whole on any violation: unknown tracer, span name or key, an invalid
  value, a forbidden key, events, links or a status description. That catches a span made by
  bypassing the wrapper.
- Unhandled errors become a plain 500 and one log line naming the exception's class
  (`ContentFreeErrors` in `web.py`). Without it, Starlette and uvicorn log the traceback, whose
  message can carry content.
- The anthropic SDK's own tracing and trace-header propagation are off (`SDK_TRACING_OFF` in
  `app/llm.py`), and its loggers are pinned to WARNING: at DEBUG it logs request bodies.
- Startup stops if any content-capture switch is set to anything but off (below). Foundry and App
  Insights tracing aren't used.

**Exporting to Langfuse (`TELEMETRY_EXPORTER=otlp`, phase 2):**

- OTLP over HTTP/protobuf (Langfuse doesn't take gRPC) to `<LANGFUSE_HOST>/api/public/otel/v1/traces`,
  default host `http://localhost:3000`. Headers: `Authorization: Basic base64(public:secret)` and
  `x-langfuse-ingestion-version: 4`. `http` is accepted only for localhost; anything else needs `https`.
  `OTEL_EXPORTER_OTLP_*` variables are not read.
- The exporter sits in a `BatchSpanProcessor` on its own thread, inside the `AllowListProcessor`, so
  the allow-list still drops a violating span before it is queued. The queue is bounded and drops when
  full. A slow, dead or erroring Langfuse costs a coach turn nothing and fails no request. On app
  shutdown spans are flushed and the exporter shut down, bounded to a few seconds.
- Keys: `LANGFUSE_PUBLIC_KEY` and `LANGFUSE_SECRET_KEY`, or the files named by
  `LANGFUSE_PUBLIC_KEY_FILE` and `LANGFUSE_SECRET_KEY_FILE` (prefer a mounted file: Alaska's DevSecOps
  wiki favours file mounts over env-var secrets). Setting both forms of one key is an error. A key
  with anything but letters, digits, `-` and `_` is refused. Errors name the variable, never a value.
  The keys and the header never appear in a log, stdout, stderr or a span (canaries in
  `tests/test_telemetry.py`).
- `opentelemetry.*`, `urllib3` and `requests` loggers are pinned to WARNING and what they say is cut to
  a class name (`telemetry export problem: ConnectionError`): their messages carry URLs and response text.
  Existing loggers get the level and a filter; every root handler also gets a guard that drops their
  records below WARNING and cuts the rest, so a logger created after startup is covered too (handlers
  added to the root logger after startup are not).
- Missing or bad Langfuse settings stop startup, naming the variable.

**Local Langfuse (testing only, synthetic personas only):**

`deploy/langfuse/docker-compose.yml` runs Langfuse **v4.83.0** (web and worker images pinned to
`4.83.0`; every other image pinned too). It is Langfuse's official compose
([v4.83.0](https://github.com/langfuse/langfuse/blob/v4.83.0/docker-compose.yml)) minus the AI gateway,
with every port bound to `127.0.0.1` and Langfuse's own usage telemetry off. It is heavy: Postgres,
ClickHouse, Redis and MinIO next to web and worker, a few GB of images and about 3 GB of RAM.
Never put real goal data in it, and never expose it beyond this machine.

```sh
docker compose -f deploy/langfuse/docker-compose.yml up -d      # first start pulls the images
curl -s localhost:3000/api/public/health                         # {"status":"OK",...} when ready
```

Keys: the compose file uses Langfuse's headless initialisation (`LANGFUSE_INIT_*`, listed in the v4.83.0
compose file), so a synthetic org `alaska-local`, project `goal-coach-local` and the key pair
`pk-lf-local-goal-coach` / `sk-lf-local-goal-coach` exist from the first start. They are local
throwaway values. To make your own instead, sign in at http://localhost:3000 (`local@example.invalid`,
`local-only-password`), open Settings, API Keys, and create a pair. Then:

```sh
npm run telemetry:demo-langfuse      # a scripted and a live-mode conversation, mocked model, no model key
npm run telemetry:verify-langfuse    # reads Langfuse back and fails on anything outside the allow-list
# or run the app against it:
TELEMETRY_EXPORTER=otlp LANGFUSE_PUBLIC_KEY=pk-lf-local-goal-coach LANGFUSE_SECRET_KEY=sk-lf-local-goal-coach npm start
docker compose -f deploy/langfuse/docker-compose.yml down       # stop; the volumes (data) are kept. Add -v to wipe.
```

`telemetry:verify-langfuse` reads `/api/public/v2/observations` (v4 has no traces endpoint; a trace is the
observations sharing a `traceId`). It fails on a non-empty `input`, `output` or status message, on any
metadata key or value outside `allowlist.yaml`, on a successful `gen_ai.chat` without model, tokens or
latency, and when there is nothing to check.

**Proving the verifier fails (negative run).** The verifier is only worth something if it fails on bad
data. Steps, on the local stack only (`docs/telemetry/verify-negative-output.txt` is the recorded output):

```sh
docker compose -f deploy/langfuse/docker-compose.yml up -d
npm run telemetry:demo-langfuse             # good data
npm run telemetry:send-bad-trace-langfuse   # one bad trace, straight to Langfuse's OTLP ingestion
npm run telemetry:verify-langfuse           # must exit 1, naming the trace and observation
docker compose -f deploy/langfuse/docker-compose.yml down -v   # wipe this stack's volumes, stop it
```

Langfuse v4 accepts traces only on `/api/public/otel/v1/traces` (`/api/public/ingestion` takes scores
only), so the bad trace goes there, bypassing the app and its allow-list: the root `coach.turn`
observation has an input (`langfuse.observation.input`) and its child `gen_ai.chat` observation has an
unlisted metadata key. The script refuses any host but localhost and sends synthetic text only. Each
failure line reads `FAIL: trace <traceId> observation <observationId> (<name>): <rule>`, never a value.
`down -v` removes only the volumes named `alaska-langfuse-local_*`.

What was checked against Langfuse v4.83.0 (2026-11-24):

- `x-langfuse-ingestion-version: 4`: the OTel integration page says the header is needed on the traces
  exporter for real-time appearance in v4
  (https://langfuse.com/integrations/native/opentelemetry); the v4.83.0 source accepts values up to 4 and
  rejects higher ones ("Maximum supported: 4",
  `web/src/server/otel/processOtelIngestion.ts`).
- Endpoint and auth: `/api/public/otel` (signal path `/api/public/otel/v1/traces`), Basic auth of
  `base64(pk:sk)`, HTTP/JSON and HTTP/protobuf, no gRPC (same page).
- Input/output mapping, from the same page and `OtelIngestionProcessor.ts` at the tag: Langfuse reads
  input from `langfuse.observation.input`, `gen_ai.prompt`, `input.value`, `mlflow.spanInputs`,
  `gen_ai.tool.call.arguments` and output from `langfuse.observation.output`, `gen_ai.completion`,
  `output.value`, `mlflow.spanOutputs`, `gen_ai.tool.call.result`. Every one of these is in the
  `forbidden` list of `allowlist.yaml`, so none can reach Langfuse and input and output stay empty. Model
  comes from `gen_ai.request.model` / `gen_ai.response.model`, usage from `gen_ai.usage.*`; every other
  attribute lands in metadata, prefixed `attributes.` (what the verifier checks).
- Verified live on the pinned stack: see `docs/telemetry/`.

**Why no Langfuse SDK and no auto-instrumentation:**

- The Langfuse SDK captures function inputs and outputs by default, and its masking is redaction.
- Auto-instrumentation (`opentelemetry-instrumentation-*`, `opentelemetry-distro`,
  `opentelemetry-instrument`) records request details the allow-list never sees.
- Neither is installed, and there is no OpenTelemetry logs exporter or `LoggingHandler`.
  `tests/test_telemetry_static.py` fails if any of them appears.

**Editing the allow-list:** add the key under `attributes` with a type and an `enum` or a `regex`,
then list it under the span that carries it. Keys in `forbidden` can never be added. Then run
`npm run test:api`.

A regex must be closed, or the loader refuses it:

- anchored `^...$`;
- built only from plain characters (letters, digits, `\.`, `\-`, `\_`) and character classes of
  letters, digits, `.`, `_` and `-`, with ranges only inside a-z, A-Z or 0-9;
- each repeated `{n}`, `{m,n}` or `?` times;
- able to match at most 64 characters, or 128 for a lowercase-hex `hash: true`.

So `^\D{1,200}$`, `^[a-z\x20]{1,200}$` and `^[!-~]{1,200}$` are refused, as are `+`, `*`, `.` and
spaces.

**Content-capture switches:** startup refuses any environment variable whose name matches
`*CAPTURE*CONTENT*` (any case), and `AZURE_TRACING_GEN_AI_CONTENT_RECORDING_ENABLED`, unless it is
unset, empty, `0`, `false`, `no` or `NO_CONTENT`. The error names the variable, never its value.

**The proof** (`tests/test_telemetry.py`):

| G-12 point | Test |
|---|---|
| No canary reaches any log or trace | `test_no_canary_reaches_any_log_or_trace`, `test_scripted_mode_spans_carry_no_typed_text` |
| The global provider stays the proxy; no OTel log handler | `test_the_global_provider_stays_the_proxy_and_no_otel_log_handler_is_attached` |
| Every key is on the allow-list with a valid value; forbidden keys never appear | the canary test's last block |
| A free-text value is refused | `test_the_wrapper_leaves_out_free_text_and_unlisted_keys`, `test_every_allowed_string_rule_is_closed` |
| A span made by bypassing the wrapper is dropped | `test_a_span_made_by_bypassing_the_wrapper_is_dropped_at_export`, `test_events_and_status_descriptions_are_dropped_at_export` |
| The resource is pinned | `test_the_resource_is_pinned_and_ignores_the_environment` |
| Static checks: requirements, span API, launch commands | `tests/test_telemetry_static.py` |
| Off by default, scripted coach unchanged | `test_telemetry_is_off_by_default`; `tests/test_golden_parity.py` (byte-identical with telemetry `none` and `console`) |
| The canary test can fail | `test_control_a_debug_sdk_logger_leaks_the_prompt_and_the_detector_sees_it`, `test_control_b_without_content_free_errors_the_exception_canary_leaks_and_the_detector_sees_it` |
| Content-capture switches refuse startup | `test_a_content_capture_switch_stops_startup_naming_it_but_not_its_value` (any `*CAPTURE*CONTENT*` variable not unset, empty, `0`, `false`, `no` or `NO_CONTENT`) |

The canary test uses unique canaries in:

- the person's typed text and the model's output;
- the persona fields and the draft;
- exception messages and `OTEL_RESOURCE_ATTRIBUTES`.

It runs full mocked conversations:

- normal, a goal-setting question, out of scope;
- invalid output, refusal, an API error, a timeout, a connection error;
- a handover at the draft step, an uncaught exception, and scripted mode.

It captures:

- every span, with names, attributes, events, status descriptions and the resource;
- every log record at DEBUG;
- stdout and stderr, including the console exporter's output;
- uvicorn's access log and error logging, by driving uvicorn's own HTTP protocol in memory.


## Audit event log (EU AI Act Art 12)

**What it is, exactly:** the logging capability now; the record of record once it is shipped to the D70
destination (the SIEM). It is built as if the system is high-risk under Annex III 4(b), pending Legal.
A SQLite file goes away with its container or volume, and database triggers don't stop someone with
file access, so until it ships to the SIEM this is not yet the record of record. Langfuse stays the ops
view. Shipping to the SIEM, retention enforcement and Postgres are out of scope for now.

**Where:** the `audit_events` table in the app database (`app/db.py`), written by `app/telemetry/audit.py`.
Columns: `id`, `ts` (UTC), `event_type`, `session_id` (a random id), `attrs` (validated JSON),
`prompt_version`, `app_version`, `prev_hash`, `hash`. Metadata only (G-12): no goal text, coaching
text, manager feedback, prompt or completion, and **no user id**. `session_id` is pseudonymous, not
anonymous: `draft_outcome=saved` at time T joins to SuccessFactors' goal history (employee X modified
a goal at T), so the log is Confidential (§11.2) all the same. `draft_proposed` and `draft_outcome`
rows carry only random ids (below).

**Proposal to saved goal (Art 14, human oversight).** When the coach proposes a draft (scripted, live or
reflection) the server mints a random 128-bit hex `draftId`, returns it as the new, additive
`Proposal.draftId` in the session response, and writes it on the `draft_proposed` row with the session's
`session_id`. The browser keeps it with the goal (`proposalId`) and sends it back as an optional `draftId`
on `PUT /api/drafts/{id}` and `PUT /api/career-runway/goals/{ref}/revision`; a goal the person wrote sends
none. The server checks it and **never fails the save over it**. The id must be 32 lowercase hex characters,
the save must be a coach goal, and a `draft_proposed` row must carry the id (one indexed query of the audit
table, `ix_audit_events_proposal`). Then `draft_outcome` records `app.link` as one of:

| `app.link` | Means | Carries |
|---|---|---|
| `linked` | The proposal is proven **and** its session still exists and is this person's. The only value that says the person was checked. | `app.draft_id`, and the proposing `session_id` |
| `proposed` | **A coach proposal with this id existed, and its id came back on save.** It does **not** mean this person reviewed it: its session is gone, so the person can't be checked any more. This is what a coach draft saved **after the session expired (24 idle hours) or a demo reset** gets: the session row is gone, and the log holds no user id. Someone else presenting a proposal id after the session is gone is recorded the same way (accepted). **Never read `proposed` as `linked`.** | `app.draft_id`, and the proposing `session_id` from the proposal row |
| `unverified` | An id was sent but is malformed, has no `draft_proposed` row, belongs to someone else's still-live session, or came with a self-written goal. The goal is saved all the same. | no `app.draft_id` |
| absent | No id was sent (a self-written draft) and no earlier save of this goal named a proposal. | |

The saved goal's own id is `app.saved_draft_id`. **A save or a discard that sends no id copies the latest
`draft_outcome` row's `app.link` (and `app.draft_id`) for that saved goal, exactly as recorded, and never
looks the proposal up again.** So a link is never strengthened (`unverified` stays `unverified`, `proposed`
never becomes `linked`) and never weakened (`linked` stays `linked` after the session ends). Only a save
that sends an id is checked afresh. **A draft that is saved, edited and saved again gives
several `draft_outcome` rows with the same `app.draft_id`** (for example `accepted`, then `edited`, then
`discarded`). That is expected: each is a decision, and the shared id is what joins them to the one
proposal.

**The lookup depends on the shape of `draft_proposed`.** It matches the whole `attrs` text of the row
(`audit.proposal_session_query`), served by the partial index `ix_audit_events_proposal`. `draft_proposed`
therefore carries exactly `app.draft_id`; adding an attribute to it in `allowlist.yaml` would make every
lookup miss, so every coach save would read `unverified`. A test fails if it changes ("update the proposal
lookup (whole-attrs match) and ix_audit_events_proposal"). **TODO (D37 is closed: Azure SQL, which already uses `JSON_VALUE` behind `app/dialects.py`; this is for SQLite):** switch to
`json_extract(attrs, '$."app.draft_id"')` with an expression index (`attrs ->> 'app.draft_id'` on
Postgres), so the lookup no longer depends on the row's exact text.

**One definition, one call site, two stores.** `allowlist.yaml` defines the events (`audit_events`,
each naming the span that carries it) and their typed attributes. `audit.emit()` validates one dict
against it and writes the span and the row from that dict; a turn's and a model call's row is written
when its span ends, from the attributes the span carries. `tests/test_audit.py` asserts that a span
and its row carry identical attributes. Audit works with telemetry off.

**Events:**

| Event | When | Carries |
|---|---|---|
| `app_started` | startup | git SHA (the prompt version is a column) |
| `session_started` | a coach session is created | mode, coach |
| `turn_completed` | a coach turn finishes | the `coach.turn` span's attributes: turn index, event, step, reply kind, scope category, fallback reason, guard rule, handover, duration |
| `model_call` | each model call, including failed ones | the `gen_ai.chat` span's attributes: model, tokens, finish reason, effort, error class, duration |
| `draft_proposed` | the coach proposes a draft | the minted draft id (and the session's `session_id`) |
| `draft_outcome` | a draft is saved or discarded | saved goal id, outcome, source; when the proposal is proven, its draft id, `app.link=linked` or `proposed` and the proposing `session_id`, else `app.link=unverified` |
| `out_of_scope_declined`, `refusal`, `handover_to_scripted` | the matching turn outcome | step and the category |
| `turn_failed` | a coach turn is refused (404 no such session or reset meanwhile, 409 another tab) or raises an unhandled error | status class (`4xx` or `5xx`) and the exception's class name (`error.type`), nothing else |

`draft_outcome` is `accepted` (a coach draft saved as it came), `edited` (saved after the person changed
it), `saved` (a draft the person wrote) or `discarded` (a saved draft deleted). The person accepts a
draft in the browser, so what the server sees, and logs, is the save. Revisions of filed goals log the
same way. The demo reset is not logged.

**Write semantics:**

- `session_started`, `draft_proposed` and `draft_outcome` are written in **the same database transaction
  as the change they record**. If the row can't be written the change doesn't happen (a 500, and
  nothing saved), and if the change fails its row rolls back. There is no unlogged save.
- `turn_completed`, `model_call`, `refusal`, `out_of_scope_declined`, `handover_to_scripted`,
  `turn_failed` (and `app_started`) **fail open, loudly**. A failed write sets `app.audit_write_failed` on the span and logs
  one content-free line, `audit write failed: event=<type> error=<ExceptionClass>`. A coaching turn is
  never blocked by a failed metadata row.
- A turn that ends in an error (a 404 or 409 for a stale session, an uncaught exception) writes no
  `turn_completed`; it writes `turn_failed` instead. A request refused before the handler runs (a 401, a
  422 for a malformed body) is not a turn and writes nothing.

**Append-only and tamper evidence:**

- The code has no update or delete path (a test scans for one), and database triggers reject `UPDATE` and
  `DELETE` (created by the baseline migration through the dialect hook, `app/dialects.py`: SQLite triggers,
  T-SQL `INSTEAD OF` triggers on Azure SQL). Triggers don't stop someone with database access: they can drop them.
- Each row's `hash` is SHA-256 over the row and `prev_hash`, a chain. A unique `prev_hash` makes a fork
  fail.
- **Appends are serialised at the database.** Sync endpoints run in a thread pool, so two requests can
  append at once. Every transaction that may append goes through `db.write_txn`, which asks the dialect hook for the lock:
  `BEGIN IMMEDIATE` on SQLite, `sp_getapplock` (exclusive, transaction-owned) on Azure SQL. The chain head is read
  under it, so concurrent appends, across threads, processes and replicas, queue instead of racing for the same id.
  Both engines run the concurrency test (`npm run test:api` and `npm run test:api:mssql`).
- **External anchor.** On `app_started` and every 24 hours the app logs `audit anchor head=<hash> rows=<n>`
  to the platform log (metadata only, safe under G-12). Without an anchor the chain only catches clumsy
  edits: someone who removes the last rows, or edits the last row and recomputes its hash, leaves a valid
  chain.

**Demo reset.** `POST /api/demo/reset` wipes every demo person's drafts and coach sessions and needs only
the demo identity header. It **fails closed**: off (404) unless `DEMO_RESET_ENABLED=1`, whatever
`TELEMETRY_ENVIRONMENT` says, and any other value, an invalid one included, means off. `.env.example` sets
it for local demos; the test conftest sets it for the tests. It never touches the audit log.

**Access: the CLI only. There is no HTTP endpoint.** Both read `GOAL_COACH_DB_URL` (default: the app's database) and run from `backend/`, so a path argument is relative to there.

```sh
npm run audit:verify -- --anchor /path/to/platform.log [--anchor another.log]
npm run audit:export -- --from 2026-11-01T00:00:00Z --to 2026-12-01T00:00:00Z    # JSON lines
```

`audit:verify` recomputes the chain, checks that the triggers exist, and checks every `audit anchor` line
in the log files you give it. Exit 0: verified. 1: a problem, named (an edited row, a removed or inserted
row, a truncated tail, a missing trigger). 2: the chain is intact but no anchor was given, so a truncated
tail can't be ruled out.

**Retention.** `AUDIT_RETENTION_MONTHS` (default and minimum 6) is a setting only. **No job deletes audit
rows, and the app enforces nothing.** The retention period is Alaska Data Privacy's decision, with a
6-month minimum.

**Open question for Alaska Data Privacy:** should the session-to-person link in the app database be kept
as long as the audit log, or for less time? Shorter means an incident about a specific person can't be
investigated (Art 26(5)). Equal means an identifiable trail for as long as the audit retention, possibly 8
years. This is not a default buried in code.

**The proof** (`tests/test_audit.py`, and the audit block of the canary test in `tests/test_telemetry.py`):

| Point | Test |
|---|---|
| No canary in any audit row | `test_no_canary_reaches_any_log_or_trace` (dumps every column) |
| Every row validates; no user id | `test_every_row_validates_against_the_allow_list_and_has_no_user_id` |
| UPDATE and DELETE fail | `test_update_and_delete_are_rejected_and_the_code_has_no_such_path` |
| Verify catches an edit and a truncation | `test_verify_catches_an_edited_row`, `test_verify_catches_a_truncated_tail_through_the_anchor`, `test_verify_catches_the_last_row_edited_with_its_hash_recomputed` |
| A saved goal links to its proposal (accepted, edited, re-save, discard, revision, live); forged, malformed, other-person, lost-session and self-written ids don't; the export shows the pair | `test_propose_then_accept_links_and_the_export_shows_the_joined_pair`, `test_propose_edit_save_links_as_edited_and_a_later_save_or_discard_keeps_the_link`, `test_a_forged_or_malformed_id_saves_normally_and_is_flagged_unverified`, `test_another_persons_proposal_id_does_not_link`, `test_after_a_restart_a_proven_proposal_is_recorded_as_proposed_not_unverified`, `test_a_live_session_stays_linked_and_only_a_gone_one_becomes_proposed`, `test_a_gone_session_with_no_proposal_row_stays_unverified`, `test_another_persons_id_with_the_session_gone_records_only_proposed`, `test_a_failing_lookup_never_fails_the_save`, `test_the_draft_proposed_entry_in_the_allow_list_is_exactly_the_draft_id`, `test_an_unverified_goal_re_saved_without_an_id_stays_unverified`, `test_a_linked_goal_re_saved_after_the_session_ended_stays_linked_and_no_lookup_runs`, `test_the_no_id_path_calls_no_lookup_function_either`, `test_the_lookup_is_one_indexed_query_and_an_existing_database_gets_the_index`, `test_a_self_written_draft_has_no_link_and_an_id_on_a_self_draft_is_not_trusted`, `test_a_revision_save_links_or_flags_the_same_way`, `test_the_live_coachs_draft_gets_an_id_too`; frontend: `tests/save-draft-id.test.ts`, `tests/apply-proposal.test.ts` |
| Each path writes its events | `test_scripted_goal_path_writes_its_events`, `test_reflection_path_writes_session_and_turn_events`, `test_live_paths_write_model_calls_and_the_special_events`, `test_draft_outcomes_are_written_with_the_save_and_the_discard` |
| Span and row match | `test_a_turns_span_and_audit_row_carry_identical_attributes` |
| Concurrent appends: all rows land, chain verifies, no 500 | `test_concurrent_transactional_appends_all_land_and_the_chain_verifies`, `test_concurrent_requests_get_no_500_and_every_state_change_has_its_row` |
| `turn_failed` for 404, 409 and unhandled errors, content-free, fail open | `test_turn_failed_is_written_for_404_409_and_unhandled_errors_with_no_content`, `test_turn_failed_fails_open_the_error_is_still_what_the_person_gets`, the canary test |
| Demo reset fails closed | `test_demo_reset_fails_closed_and_never_touches_the_audit_log` |
| Transactional events roll back | `test_a_draft_save_and_its_audit_row_commit_or_roll_back_together`, `test_a_session_and_a_proposal_exist_only_with_their_rows` |
| `audit_write_failed` fires | `test_a_failed_pure_event_marks_the_span_logs_content_free_and_never_blocks_the_turn` |
| Golden parity unchanged | `tests/test_golden_parity.py` |


## Golden parity

`tests/test_golden_parity.py` rebuilds the scripted coach's full behaviour
(`tests/golden_snapshot.py`):

- every draft path (8,800 drafts);
- 4,400 conversations, with every invalid event probed at every step;
- 1,539 reflection paths;
- the SMART notes and the stage sizing;
- request validation over the API, and the OpenAPI document.

It compares each section's SHA-256 with `tests/fixtures/golden_parity.json`, taken from the baseline
before the `agent_config.yaml` move (commit `73fec44`), once with telemetry `none` and once with
`console`. A failure names the section that changed. Regenerate the manifest only for an intended
behaviour change, and say so in the commit.

To regenerate it, from `backend/`: `python3 tests/regen_golden.py --write --why "<what changed>"`
(offline and deterministic; add `--dump DIR` to write each section's JSON). To see what moved,
dump the old commit from a clean copy and this one, then run
`python3 tests/golden_compare.py OLD_DIR NEW_DIR`: it says, per section and per person, whether their
items are identical, removed or added. The back-office re-baseline (commit message and the
`rebaselines` entry in the manifest) removed the frontline people and added the two illustrative
families this way.
