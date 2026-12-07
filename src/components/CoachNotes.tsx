import { useState } from 'react'
import { api } from '../api/client.ts'
import type { ObservationsResponse } from '../api/types.ts'
import type { GoalDraft } from '../lib/goal-form.ts'

interface Props {
  personaId: string
  goal: GoalDraft
  onDismiss: () => void
}

type Look = { status: 'offer' } | { status: 'loading' } | { status: 'error'; message: string } | { status: 'ready'; data: ObservationsResponse }

/** The opt-in second look after a self-written goal is saved. Observations only, never a verdict. */
export function CoachNotes({ personaId, goal, onDismiss }: Props) {
  const [look, setLook] = useState<Look>({ status: 'offer' })
  const headingId = `notes-${goal.id}`

  const takeALook = () => {
    setLook({ status: 'loading' })
    api.observations(personaId, goal).then(
      (data) => setLook({ status: 'ready', data }),
      (e: Error) => setLook({ status: 'error', message: e.message }),
    )
  }

  if (look.status !== 'ready') {
    return (
      <aside className="coach-notes" aria-labelledby={headingId} aria-busy={look.status === 'loading'}>
        <img src="/img/alaska-tail.svg" alt="" className="notes-avatar" width="22" height="28" />
        <div className="notes-body">
          <p id={headingId} className="notes-lead">
            Saved. Want a second look? I can read it against Alaska's Guide to Writing SMART Goals.
          </p>
          {look.status === 'error' && (
            <p className="notes-error" role="alert">
              {look.message}
            </p>
          )}
          <div className="notes-actions">
            <button
              type="button"
              className="btn btn-secondary btn-sm"
              onClick={() => look.status !== 'loading' && takeALook()}
              aria-disabled={look.status === 'loading' || undefined}
            >
              {look.status === 'loading' ? 'Taking a look…' : look.status === 'error' ? 'Try again' : 'Yes, take a look'}
            </button>
            <button type="button" className="btn btn-ghost btn-sm" onClick={onDismiss}>
              No thanks
            </button>
          </div>
        </div>
      </aside>
    )
  }

  return (
    <aside className="coach-notes is-open" aria-labelledby={headingId}>
      <img src="/img/alaska-tail.svg" alt="" className="notes-avatar" width="22" height="28" />
      <div className="notes-body">
        <p id={headingId} className="notes-lead">
          Here's how it reads against Alaska's guide.
        </p>
        <dl className="notes-list">
          {look.data.observations.map((o) => (
            <div key={o.letter} className={`note-item note-${o.status}`}>
              <dt>
                {o.name}
                <span className="note-def">{o.definition}</span>
              </dt>
              <dd>{o.note}</dd>
            </div>
          ))}
        </dl>
        <p className="notes-closing">{look.data.closing}</p>
        <div className="notes-actions">
          <button type="button" className="btn btn-ghost btn-sm" onClick={onDismiss}>
            Done
          </button>
        </div>
      </div>
    </aside>
  )
}
