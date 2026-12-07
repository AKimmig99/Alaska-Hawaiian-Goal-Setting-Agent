import pencilIcon from '@alaskaairux/icons/dist/icons/interface/edit-stroke.mjs'
import { Icon } from './Icon'
import type { FiledGoal } from '../api/types.ts'
import { formatDate, formatDue } from '../lib/format.ts'
import { REVISION_PENDING, UNSAVED_REVISION } from '../lib/revision.ts'

interface Props {
  goal: FiledGoal
  index: number
  /** Unsaved edits to the revision held in this browser. */
  dirty: boolean
  onRevise: (trigger: HTMLButtonElement) => void
}

/** A goal already submitted in Career Runway (mock data). Read-only; edits become a revision. */
export function SubmittedGoalCard({ goal, index, dirty, onRevise }: Props) {
  const chip = dirty ? { text: UNSAVED_REVISION, cls: 'chip-warn' } : goal.revision ? { text: REVISION_PENDING, cls: 'chip-warn' } : null
  return (
    <article className="filed-card" aria-labelledby={`filed-${goal.ref}-label`}>
      <div className="summary-main">
        <p id={`filed-${goal.ref}-label`} className="eyebrow">
          Submitted goal {index + 1} · mock data
        </p>
        <p className="summary-text">{goal.description}</p>
        <p className="summary-meta">
          <span>{goal.category ?? 'No category'}</span>
          <span aria-hidden="true">·</span>
          <span>{formatDue(goal.dueDate)}</span>
          <span className="chip">{goal.status}</span>
          {goal.initiatives.map((i) => (
            <span key={i} className="chip chip-quiet">
              {i}
            </span>
          ))}
        </p>
        <p className="filed-submitted">
          Last changed {formatDate(goal.lastModified)}
          {chip && <span className={`chip ${chip.cls}`}>{chip.text}</span>}
        </p>
      </div>
      <button type="button" className="btn btn-secondary btn-sm" onClick={(e) => onRevise(e.currentTarget)}>
        <Icon icon={pencilIcon} /> {goal.revision || dirty ? 'Continue revision' : 'Revise'}
        <span className="sr-only"> submitted goal {index + 1}</span>
      </button>
    </article>
  )
}
