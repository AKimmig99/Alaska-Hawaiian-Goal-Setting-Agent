# Fixtures

Verbatim copies of the Stage 1 grounding fixtures from the Alaska Goals packet
(`Design/Fixtures/`, generated 2026-11-04). The back end reads them at runtime
(`backend/app/coach/reference.py`, dropping `_`-prefixed annotation keys). The UI
mirrors only the picklists and limits in `src/data/career-runway.ts`, which
`tests/fixtures.test.ts` checks against `career-runway-template.json`.

| File | What it is | Real or synthetic |
|---|---|---|
| `career-runway-template.json` | Goal fields and limits, the three categories, four statuses, four initiatives | Real, confirmed against the live Career Runway form (2026-10-28) |
| `smart-guidance.json` | Alaska's SMART definitions, action verbs and measurement vocabulary | Real, quoted verbatim from the *Guide to Writing SMART Goals* (2026-11-04) |
| `career-framework.json` | Career stages with their key questions and key elements | Real, quoted verbatim from the career map framework (2026-10-29) |

The content is real Alaska guidance and is not sensitive. The two demo people in
`backend/app/coach/personas.py` are invented; nothing here is employee data.

Rules the code honours:

- **No SMART score.** Not every goal needs all five elements. Observe, never score, block or badge.
- **Size to stage, never step.** The framework defines criteria per stage (Core, Professional, ...), not per step.
- **Exact picklist text.** Category, Initiative and Status labels are shown exactly as Career Runway shows them.

Do not edit these files by hand. If the source changes, copy it again and run `npm test` and `npm run test:api`.
