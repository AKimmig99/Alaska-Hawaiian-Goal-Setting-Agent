# `npm run sf:poc`: SuccessFactors preview evidence (A-03 to A-06) and the token-flow proof

For whoever runs it against Alaska's **preview** instance (`https://api41preview.sapsf.com`, DC41), as the **named test user**.
One command, several subcommands. It captures the evidence Linear tasks A-03 to A-06 need, as a **shape-only** report in a
git-ignored folder. Nothing here has been run against a real tenant yet: everything below is built and tested against fakes only.

```
npm run sf:poc -- <command> [flags]

  roundtrip       A-03   authenticate, read the test user's goals, record the plan ids and preview limits
  read-surface    A-04   Goal_<plan>, User, manager up and down, teamMembersSize, $metadata names/types/MaxLength vs the API guide and LLD-05
  write-path      A-05   insert, read back, exact-length round trips, a validation failure; --extended: merge, upsert, $batch
  sensitive       A-06   request the configured sensitive fields; record present / absent / empty / 403 / 404, never values
  check           (default) the original proof: token, read, create and delete one marked goal, modifier, a restricted-field probe
  purge-evidence  delete the report files this tool wrote
```

Try everything first with no network and no credentials: `npm run sf:poc -- roundtrip --fake` (`--flow ias` for the IAS fake).

## The token flow is chosen, not defaulted

`token_flow` in `sf-poc.toml` (and `SF_TOKEN_FLOW` for the app) is **required**: `saml-keyvault` or `ias`. There is no default in the code; each
environment states its choice. **The alpha uses `saml-keyvault`** (decision G-30), so it comes first below; `ias` is supported and documented second.

### saml-keyvault (the alpha)

The harness signs **one** SAML assertion with the Key Vault key and exchanges it at `<api host>/oauth/token`. The private key never leaves
Key Vault. **It mints a token only for the configured `user_id`**, and `--as` with anyone else is refused: the key could sign for any user (R98),
so the harness must not. One attempt per run, no retry: repeated bad assertions can lock the test user or the OAuth client.

Prerequisites:
- `az login` as an identity with **Key Vault Crypto User** on the key (or a workload identity).
- The certificate (public half of the Key Vault key) **registered on the OAuth client** in preview (Manage OAuth2 Client Applications), and the client's
  API key as `client_id`.
- The test user's SuccessFactors user ID, and the real goal plan template ID(s).
- The settings in `sf-poc.toml`: `keyvault_key_id`, `cert_path`, `saml_issuer`, `saml_audience` (SAP's guide contradicts itself on the last two:
  confirm them with Alaska).

### ias (supported)

See "IAS flow" at the end: the person signs in with a browser (authorization code + PKCE) and IAS exchanges their token. Same commands.

## Safety rules (read before the first real run)

1. **Assume preview may be a production copy.** By default the report holds **shape, not values**: field names, JSON types, MaxLength, status codes, counts,
   and response headers with `Authorization` (and cookies) stripped. **Values appear only for goals the named test user created in this run.** For anyone
   else's records: counts and **hashed** ids (a per-run salt, so a hash can't be matched or guessed). Sensitive fields: `present / absent / empty / 403 / 404` only.
2. **Where the evidence lives.** `evidence_dir` (default `evidence/sf-poc/`, git-ignored): each run writes `<UTC date>-<command>.md` and `.json`. **Keep it on an
   encrypted disk.** After you have filed the results (in the vault / Linear), **delete it: `npm run sf:poc -- purge-evidence --yes`**. It deletes only the files this
   tool wrote.
3. **Writes need consent, as a reference.** `write-path` refuses to run unless you pass **`--write-consent "<who, date, channel>"`** (three parts, e.g. `"Lorence Alacar, 2026-12-01, Teams"`); it is written into the evidence report. Not needed for `--dry-run`. Before that, **get Lorence's or Rizing's OK for writes** on preview,
   and **ask whether creating a goal on preview triggers workflows or notifications** (to managers, to HR). `--dry-run` lists exactly what would be created, changed and
   deleted and calls nothing: show it to them. Every write is the **named test user's own goal, in the one configured plan** (`test_goal_plan_id`), tagged `[sf:poc <run marker>]`.
4. **Cleanup is asserted.** `write-path` deletes everything it created, even if a step failed halfway, and then checks no goal tagged with the run marker is left, **paging through all of the test user's goals in the plan** (following `__next`), not just the first page. If one is,
   the step says `LEFT BEHIND` with the goal ids: delete them by hand.
5. **No auth failures on purpose.** Repeated bad tokens or assertions can lock the test user or the OAuth client, so the harness never sends one. The deliberate
   failure in `write-path` is a validation failure (a bad enum, an over-length value).
6. **No tokens, assertions, keys, cookies or Authorization headers** in the console, logs or evidence files (a test reads the files a `--fake` run writes).
7. **Don't run `--extended` on a tenant you haven't cleared** with Alaska: Merge, Upsert and a `$batch` probe are extra writes (only ever on the goal this run created).

## Run steps for each Linear task

Common first step: `cp sf-poc.example.toml sf-poc.toml` and fill it in (it is git-ignored). Tell **Jack Giardina** before the first call (A-03 needs it).

### A-03 (LIN2-44): authenticated round trip

- **Prerequisites:** A-02's token mechanism in place (saml-keyvault: the certificate registered); test access from Lorence; the test user id; the real plan id(s).
- **Command:** `npm run sf:poc -- roundtrip`
- **Look for in the report:** `token` ok for the named user; **Goal plan templates found** (the real goal plan ids: put them in `goal_plan_ids` / `SF_PLAN_YEARS`);
  the goal count per plan; **Preview limitations seen** (rate-limit, retry and version headers: note the 50-per-minute `Goal_` budget if a 429 appears); the base URL is
  only in `sf_api_host`.
- **File:** the plan ids, the observed limits, and the report (A-03's "captured request/response" is the calls table plus the shape).

### A-04 (LIN2-45): the read surface

- **Prerequisites:** A-03 done.
- **Command:** `npm run sf:poc -- read-surface`
- **Look for:**
  - `Goal_<plan>` properties and types; `User` properties; **upward** manager chain (`$expand`); **downward** `$filter=manager/userId eq ...`;
  - **teamMembersSize**: `present / absent`, its type, and whether it equals the direct-report count;
  - **LLD-05 lengths vs the service**: `$metadata` MaxLength for the Goal Description property (LLD-05 expects **500**) and Measure of Success (**1,000**), and
    whether LLD-05's own names (`goal_description`, `measure_of_success`) exist or the API guide's (`name`, `metric`) do. If the API guide names differ, set `[fields]`;
  - **Goal names: observed vs API guide**: any guide field not observed is a divergence to file.
- **File:** every WARN (divergence from the guide or LLD-05) with the report.

### A-05 (LIN2-48): the write path

- **Prerequisites:** A-04 done; **consent** (safety rule 3); G-03 (which Goal Management version) known.
- **Commands:**
  1. `npm run sf:poc -- write-path --dry-run` (show this to Lorence/Rizing first)
  2. `npm run sf:poc -- write-path --write-consent "<who, date, channel>"`
  3. optionally `npm run sf:poc -- write-path --write-consent "<who, date, channel>" --extended` (Merge, Upsert on a goal this run created, a read-only `$batch`)
- **Look for:**
  - **Exact-length round trips** (SAP KBA 3785922, silent truncation): a 500-character description and 1,000-character measure, ASCII and an accented variant, compared
    **byte for byte**. `identical` is the pass; `TRUNCATED` is a finding. **"Does the limit count characters or bytes?"** gives the verdict from the accented goal (its 500
    characters are more than 500 bytes);
  - **Validation failures**: a bad `state` and a 5,000-character description. `refused` is good; `ACCEPTED, N chars kept` means silent truncation instead of a validation error;
  - with `--extended`: whether **MERGE** and **UPSERT** applied (the read-back is the proof: upsert can answer 200 and fail per record) and what the **`$batch`** probe returned;
  - **modifier**: the goal's recorded modifier should be the test user;
  - **Cleanup**: `goals_left_behind` must be empty.
- **File:** the report, the characters-vs-bytes verdict, the truncation result, the Merge/Upsert/`$batch` behaviour, and the validation failure (for the ADR-010 note).

### A-06 (LIN2-46): CON23 sensitive fields

- **Prerequisites:** A-03 done; **ask Rizing or Alaska to name the entities and fields** for compensation, past performance and race-related data. The example config carries
  **candidate names only**: replace them in `[[sensitive]]`.
- **Command:** `npm run sf:poc -- sensitive`
- **Look for:** each item's result. `403`, `404`, `empty` and `absent` (OK) mean the test user's role does not get a value. **`present` is a FAIL**: a value came back (not shown); that role
  can read it, which D72 / D76 must account for. **A 400 is not an all-clear.** A typo'd entity path, a bad `$filter` or a malformed key also answer 400, and then the probe never asked
  the question. So a 400 is `absent` only when SuccessFactors' error says the **property is unknown and names the probed field**; if `$metadata` lists the field, the 400 is a
  **`query-error`** (WARN: fix the path or filter and re-run); any other 400 is **`other:400`** (WARN), and a 404 for an entity that isn't in `$metadata` is **`other:404`** (WARN: a typo?).
  Re-run until every item is OK or `present`. (TODO on the first run: confirm the real error code and text for an unknown property.)
- **File:** the table, with which names were probed, plus Rizing/SAP's written answer on API-level restriction (this harness only shows what one role gets back).

## What to confirm on the first real run (the fake only proves our reading)

- the `/oauth/token` request and the token's lifetime (saml-keyvault: 24 h), and that the certificate and Issuer/Audience are accepted;
- the URL and shape of `$metadata` (we use `/odata/v2/$metadata`), and that it carries `MaxLength`;
- whether `teamMembersSize` is a `User` property at all, and what a goal create requires (category, state values, dates) for the configured plan;
- how a too-long value or a bad enum is reported (we assume HTTP 400; a refusal might be a 200 with an error body), and the MERGE verb (we tunnel `X-HTTP-Method: MERGE` on a POST), the upsert reply, and `$batch`;
- the sensitive entities' real names and answers; that `400` really means "unknown property";
- rate-limit headers (the fake invents `x-fake-ratelimit-remaining`), and whether creating a goal on preview triggers workflows or notifications.

A sample report from a `--fake` run (the format only, no real data) is in [`docs/sf-auth/sample-evidence-fake-write-path.md`](../../../docs/sf-auth/sample-evidence-fake-write-path.md).

## IAS flow (`token_flow = "ias"`)

For one test user, does a token IAS issues let the app read and write that person's goals in SuccessFactors, as that person? The CLI opens the IAS sign-in in a browser (authorization code
+ PKCE, caught on `http://localhost:<port>/callback`), then **exchanges** the token at `<IAS tenant>/oauth2/token`:
`grant_type=urn:ietf:params:oauth:grant-type:jwt-bearer`, `assertion=<the token>`, `resource=urn:sap:identity:application:provider:name:<dependency>`, authenticating the app with a
**private-key JWT** (no client secret anywhere). It requires a **JWT** access token back. Prerequisites and settings are in the list below; the commands above all work with it.

- `--assertion-token id|access` (default `id`): which of the person's IAS tokens is the assertion. The SF API guide uses the **id_token**; SAP KBA 3532791 the **access token**.
  Try both on the first run. The subject check reads the user claim from whichever token is the assertion.
- `--user-token-file FILE` instead of the browser (over SSH, or a token Rizing supplies).
- `--as USER_ID` acts as another test user (the IAS token must name them, or nothing is exchanged).
- `check --expect-refused`: signs in a user **outside the pilot group** and expects the exchange to be refused, printing the OAuth error code to match on. Against the fake it is
  `invalid_grant` (HTTP 400): **the fake's placeholder**; replace it with what the preview tenant answers.

**Acting as the right person.** Before anything is exchanged, and again on the result, the CLI checks that the token names the user in `user_id` (or `--as`) in the claim `user_claim`
(default `login_name`; which claim really names the SuccessFactors user is **to confirm**). A token for someone else is refused (`subject_mismatch`) and not used. The app makes the same check.

IAS settings needed (asks 3 and 5 of the token-flow note), on the **IAS OIDC application** (a confidential client):
- **JWT-bearer grant on**, with a **dependency to SuccessFactors** set to "All APIs" (its name is `dependency_name`).
- **Client authentication by private-key JWT**; register the public key or certificate for the key file.
- **Access Token Format = JSON Web Token** (the CLI refuses an opaque token: `not-jwt`).
- "Allow all APIs for principal propagation" under Provided APIs (which application it belongs on is unclear in SAP's text).
- Password and Client Credentials grants **off**; no `sf_technical_access` dependency; a short `max_exchange_period`; the application restricted to the **pilot user group**.
- **Authorization code grant on, and `http://localhost:<port>/callback` registered**, with the `openid` scope. Preferably on this same application: for a same-tenant token SAP says the assertion's
  `aud` must be the *requesting* client's id, so a separate test application's token is probably refused at the exchange (the fake refuses it too).
- In SuccessFactors: the role-based permissions for the test user, and the API permission OData needs for OAuth users (ask 5: unsettled; "SFAPI User Login" is the wrong one).

| `check` step | If it fails |
|---|---|
| `private key` | not an unencrypted RSA PEM of 2048+ bits. |
| `user IAS token` | `login-timeout`, `login-port-busy` (change `[login] port`), `login-access_denied`, `login-code-refused` (redirect URI / client), `login-no-id-token` (add `openid`), `login-access-token-not-jwt` (`--assertion-token access` needs Access Token Format = JWT). |
| `token subject` | the token doesn't name `user_id` / `--as` in `user_claim`: wrong person signed in, or the claim name is wrong. |
| `token exchange` | the OAuth error code: `invalid_client` (key not registered, or the client assertion's `aud`: we send the token endpoint URL), `invalid_grant` (the user's token refused), `invalid_target` (dependency name), `not-jwt`, `subject_mismatch`. |
| `read` / `create` / `delete` | SuccessFactors' error code, e.g. `COE0001` not authorized. |
| `recorded modifier` | `warn`: SuccessFactors recorded someone other than the signed-in user. |
| `restricted field` | `FAIL`: the role can read what it should not. |

## What the fakes do and don't prove

`--fake` and the tests run against `ias_fake.py` and the POC fake SuccessFactors (`fakes.py`). They prove the CLI sends the shapes we read in SAP's documents and records what it should.
They do not prove the real services accept them. Every assumption is a TODO in those files and on the list in [`docs/sf-auth/ias.md`](../../../docs/sf-auth/ias.md).
