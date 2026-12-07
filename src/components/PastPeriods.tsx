import copyIcon from '@alaskaairux/icons/dist/icons/interface/copy-paste-stroke.mjs'
import { Icon } from './Icon'
import type { ReactNode } from 'react'
import type { FiledGoal, FiledPeriod } from '../api/types.ts'
import { formatDue } from '../lib/format.ts'

interface Props {
  periods: FiledPeriod[]
  status: 'loading' | 'ready' | 'error'
  hint: string
  canCopy: boolean
  onUse: (goal: FiledGoal) => void
  /** Shown above the periods, e.g. goals the person has come back to. */
  lead?: ReactNode
}

/** Earlier goal plans, read-only. A past goal can start a new draft for this period. */
export function PastPeriods({ periods, status, hint, canCopy, onUse, lead }: Props) {
  if (status !== 'ready') return null
  return (
    <section className="past-section" aria-labelledby="past-heading">
      <div className="list-head">
        <h2 id="past-heading" className="section-title">
          Past periods
        </h2>
      </div>
      <p className="list-lede">Read-only. Nothing here changes what's in Career Runway (mock data).</p>
      {periods.length === 0 ? (
        <p className="panel-empty">No past goals in Career Runway (mock data).</p>
      ) : (
        <>
          {lead}
          {periods.map((p) => (
            <details key={p.planYear} className="past-period">
              <summary>
                <span className="past-name">{p.planName}</span>
                <span className="past-meta">
                  {p.goals.length} {p.goals.length === 1 ? 'goal' : 'goals'} · mock data
                </span>
              </summary>
              <ol className="goals past-goals">
                {p.goals.map((g, i) => (
                  <li key={g.ref}>
                    <article className="past-card" aria-labelledby={`past-${g.ref}`}>
                      <p id={`past-${g.ref}`} className="eyebrow">
                        {p.planYear} goal {i + 1}
                      </p>
                      <p className="summary-text">{g.description}</p>
                      <details className="past-measure">
                        <summary>Measure of Success</summary>
                        <p>{g.measure || 'None'}</p>
                      </details>
                      <p className="summary-meta">
                        <span>{g.category ?? 'No category'}</span>
                        <span aria-hidden="true">·</span>
                        <span>{formatDue(g.dueDate)}</span>
                        <span className="chip">{g.status}</span>
                        {g.initiatives.map((x) => (
                          <span key={x} className="chip chip-quiet">
                            {x}
                          </span>
                        ))}
                      </p>
                      <div className="past-actions">
                        <button
                          type="button"
                          className="btn btn-secondary btn-sm"
                          aria-disabled={!canCopy || undefined}
                          aria-describedby={`past-${g.ref}-hint`}
                          onClick={() => canCopy && onUse(g)}
                        >
                          <Icon icon={copyIcon} /> Use as a starting point
                          <span className="sr-only">
                            {' '}
                            ({p.planYear} goal {i + 1})
                          </span>
                        </button>
                        <p id={`past-${g.ref}-hint`} className="field-hint">
                          {hint}
                        </p>
                      </div>
                    </article>
                  </li>
                ))}
              </ol>
            </details>
          ))}
        </>
      )}
    </section>
  )
}
