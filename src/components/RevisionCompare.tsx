import type { FiledGoal } from '../api/types.ts'
import { formatDate } from '../lib/format.ts'
import type { GoalDraft } from '../lib/goal-form.ts'
import { compareGoals, type FieldChange } from '../lib/revision.ts'

function show(field: FieldChange['field'], value: string): string {
  return (field === 'Start Date' || field === 'Due Date') && /^\d{4}-\d{2}-\d{2}$/.test(value) ? formatDate(value) : value
}

/** "What changed": the revision against what's in Career Runway, in plain words, changed fields only. */
export function RevisionCompare({ filed, revision, headingId }: { filed: FiledGoal; revision: GoalDraft; headingId: string }) {
  const changes = compareGoals(filed, revision)
  return (
    <section className="revision-compare" aria-labelledby={headingId}>
      {/* Not a live region: it would chatter on every keystroke. */}
      <h4 id={headingId} className="compare-title">
        What changed{changes.length ? ` (${changes.length} ${changes.length === 1 ? 'field' : 'fields'})` : ''}
      </h4>
      {changes.length === 0 ? (
        <p className="compare-empty">No changes yet. Edit your revision to see what's different from Career Runway.</p>
      ) : (
        <ul className="compare-list">
          {changes.map((c) => (
            <li key={c.field}>
              <span className="compare-field">{c.field}</span>
              {c.kind === 'text' && (
                <p className="compare-text">
                  {c.parts.map((p, i) =>
                    p.kind === 'same' ? (
                      <span key={i}>{p.text}</span>
                    ) : p.kind === 'added' ? (
                      <ins key={i}>
                        <span className="sr-only">added: </span>
                        {p.text}
                      </ins>
                    ) : (
                      <del key={i}>
                        <span className="sr-only">removed: </span>
                        {p.text}
                      </del>
                    ),
                  )}
                </p>
              )}
              {c.kind === 'value' && (
                <p className="compare-value">
                  <span className="sr-only">changed from </span>
                  <span className="compare-from">{show(c.field, c.from)}</span>
                  <span aria-hidden="true"> → </span>
                  <span className="sr-only"> to </span>
                  <span className="compare-to">{show(c.field, c.to)}</span>
                </p>
              )}
              {c.kind === 'set' && (
                <p className="compare-value">
                  {c.added.length > 0 && <span>added {c.added.map((i) => `“${i}”`).join(', ')}</span>}
                  {c.added.length > 0 && c.removed.length > 0 && <span aria-hidden="true"> · </span>}
                  {c.removed.length > 0 && <span>removed {c.removed.map((i) => `“${i}”`).join(', ')}</span>}
                </p>
              )}
            </li>
          ))}
        </ul>
      )}
    </section>
  )
}
