# Role context: interfaces (Part 2)

Spec: the plan "Alaska-Goals-Role-Context-Plan" (Part 2, "Changes after Jeff's review"), LLD-02, LLD-04.
Records and constants: `backend/app/rolecontext/model.py` (the contract; do not change without the integrator).

## Process split (LLD-04, CON18)
- **Jobs** (`backend/app/jobs/`, `app/connectors/graph/library.py`, the Graph credential): list and download the JD
  library, clean, write `role_contexts`. Never import SuccessFactors (CON18: `startup_check_cron()` first).
- **Web** (`app/web.py` and everything it imports): reads `role_contexts` and SuccessFactors as the person. Never imports
  `app.jobs`, `app.connectors.graph.library` or the refresh code (structural test).
- **Shared, web-safe** (`backend/app/rolecontext/`): model, titles, cleaner, store, matching, fixtures, mock seed.

## Module map and owners
| File | Lane | Contents |
|---|---|---|
| `rolecontext/titles.py` | B | `normalise_title(s: str) -> str`: NFKC, casefold, punctuation to space, collapse whitespace, strip |
| `rolecontext/clean.py` + `headings.yaml` | B | `CleanerConfig`, `load_cleaner_config(path=None)`, `clean_docx(data: bytes, cfg=None) -> CleanResult` |
| `rolecontext/store.py` + table in `db.py` | B | `RoleContextRepo(engine)`: `upsert(rec)`, `get(key)`, `all()`, `state() -> dict[key, (item_id, etag)]`, `delete(keys)` |
| `rolecontext/matching.py` + `aliases.yaml` | B | `load_aliases(path=None)`, `match_role(user_title, repo, aliases) -> Match` |
| `rolecontext/jd_fixtures.py` | B | synthetic .docx builder and `JD_FIXTURES: tuple[JdFixture, ...]` (generated in code, no binary in git) |
| `rolecontext/mock_seed.py` | B | `seed_mock_role_contexts(engine)`: empty table only; fixtures through `clean_docx`, synthetic item ids |
| `connectors/graph/library.py`, `fake_library.py`; additions to `graph/client.py`, `connectors/config.py` | A | list (paged), download, eTag skip; `FakeGraph` document library |
| `jobs/refresh_content.py`, `jd_config.py`, `jd_export.py`, `jd_check_config.py`, `package.json` scripts | A | the job and its commands |
| `coach/role_context.py`, SF client additions, `coach/state_machine.py` fields, `api/routes.py`, `api/schemas.py`, `web.py`, `coach/live/*`, `src/**`, `tests/*.ts` | C | session context, agent input, UI |

## Cleaner contract (lane B)
`clean_docx(data) -> CleanResult(status, reason, sections)`. Fail closed: any doubt is a rejection.
- Reads the .docx package itself (zipfile + lxml; no new dependency): `word/document.xml` body only. **Accepted text
  only**: skip `w:del`, `w:delText`, runs with `w:vanish`, comment parts, headers, footers, footnotes/endnotes, text boxes
  (`mc:AlternateContent` fallback and `w:txbxContent`), fields' instructions, `w:instrText`. Links, images, embedded
  objects dropped (text only). Tracked insertions (`w:ins`) are accepted text.
- Headings: a paragraph is a heading if its style is `Heading N` / `Title`-like or it is a short bold-only paragraph;
  the text is matched (normalised) against `headings.yaml` synonyms for `summary`, `responsibilities`, `skills`. Text
  under any other heading (pay, total rewards, benefits, ...) is dropped. Text before the first heading is dropped.
  No recognised heading: `status=no_headings, reason=no_headings`.
- Reject checks run on the **kept** text (and the allow-listed heading texts): currency symbol or code, number range with
  a thousands separator, "per hour"/"per annum", and the words grade, band, salary, bonus, compensation.
  `status=rejected`, `reason` = the category only (never the matched text), `sections={}`.
- Each section capped (default 1500 chars, config `max_section_chars`; cut at a word boundary, no ellipsis trick).
- Not a zip / bad XML: `status=rejected, reason=unreadable`. Headings but no text: `rejected, empty`.
- Never logs or raises with content. No I/O.

## Store contract (lane B)
Table `role_contexts` in `app/db.py` (SQLAlchemy Core, engine-neutral): PK `normalised_title`; `display_title`,
`source_item_id`, `source_etag`, `source_modified` (nullable), `status`, `reason` (nullable), `section_summary`,
`section_responsibilities`, `section_skills` (Text, nullable), `fetched_at`. Upsert by normalised title (idempotent).

## Matching contract (lane B)
`match_role(user_title: str | None, repo, aliases) -> Match(outcome, record|None, via, reason|None)`:
1. normalise the SuccessFactors title; no title: `unmatched/no_title`.
2. exact normalised-title hit, else alias map hit (`aliases.yaml`: `aliases: {"<user title>": "<JD title>"}`, both sides
   normalised on load; a key listed twice or an alias that is itself a key chain is a config error).
3. record missing: `unmatched/no_match`; status `ambiguous`: `unmatched/ambiguous`; status rejected/no_headings:
   `unmatched/unusable`; ok: `matched`, `via` = `exact` | `alias`.
Unmatched means no role context: the coach falls back to the role-family vocabulary.

## Refresh job contract (lane A)
`python -m app.jobs.refresh_content [--fake] [--dry-run]` from `backend/`. Config only (env; see `jd_config.py`):
`JD_MODE` (mock|live), `JD_TENANT_ID`, `JD_CLIENT_ID`, `JD_CLIENT_CERT_PATH`, `JD_CLIENT_KEY_PATH` (file paths),
`JD_SITE_HOST`, `JD_SITE_PATH` (or `JD_SITE_ID`), `JD_LIBRARY_NAME`, `JD_FOLDER` (optional), plus
`JD_HEADINGS_FILE`, `JD_ALIASES_FILE` (optional overrides), `GOAL_COACH_DB_URL`. Lists with paging (`@odata.nextLink`,
same-origin only), honours `Retry-After`, downloads only `.docx` items whose eTag differs from the stored one, groups
by normalised title (two files, one title: one `ambiguous/duplicate_title` row, no download), prunes rows for files that
left the library (only after a complete listing, never when the listing is empty), upserts. `--dry-run` writes nothing
and prints what would change. Output: counts and reason categories only, never JD text, goal text or file names that
are not titles. Exit 0 ok, 1 config error, 2 partial failure.

## Session contract (lane C)
`input.schema.json` gains two required top-level properties:
- `role_context`: null, or `{job_title ≤128, source_title ≤128, source_version ≤32, summary|null ≤1500,
  responsibilities|null ≤1500, skills|null ≤1500}`.
- `existing_goals`: array (max 10) of `{name ≤200, description|null ≤400}`.
They are captured **once at session start** (stored on the session) and sent in a **stable prefix content block**
(`<session_context>`, `cache_control: ephemeral`) ahead of the per-turn `<turn_input>` block, identical every turn. The
content is JSON, `<` escaped, delimited as data. SuccessFactors job code and career step are read for the role card but
never sent to the model.
Session start reads (as the person): SF User (title, department, job code, career step: property names configurable,
`none` allowed), current-plan-year goals through the allow-list (SF `name` -> `name`; `metric` (Measure of Success) ->
`description`; nothing else leaves the adapter), and `RoleContextRepo` + `match_role`. API: additive only
(`GET /api/role-context` for the card: `{title, titleSource, roleDescription: {title, date}|null, match, via}`).
