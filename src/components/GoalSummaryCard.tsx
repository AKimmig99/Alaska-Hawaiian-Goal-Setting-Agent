import pencilIcon from '@alaskaairux/icons/dist/icons/interface/edit-stroke.mjs'
import { Icon } from './Icon'
import { formatDue } from '../lib/format.ts'
import type { GoalDraft } from '../lib/goal-form.ts'

interface Props {
  goal: GoalDraft
  index: number
  dirty: boolean
  onEdit: () => void
}

function excerpt(text: string): string {
  const t = text.trim()
  if (t.length <= 110) return t
  const cut = t.slice(0, 110)
  return `${cut.slice(0, cut.lastIndexOf(' ') > 60 ? cut.lastIndexOf(' ') : 110)}…`
}

export function GoalSummaryCard({ goal, index, dirty, onEdit }: Props) {
  const empty = goal.description.trim() === ''
  const chip = dirty
    ? { text: 'Unsaved changes', cls: 'chip-warn' }
    : goal.savedAt
      ? { text: 'Saved here · not in Career Runway', cls: 'chip-tint' }
      : null
  return (
    <article className="goal-summary">
      <div className="summary-main">
        <p className="eyebrow">Goal {index + 1}</p>
        <p className={`summary-text${empty ? ' is-empty' : ''}`}>{empty ? 'Not started yet' : excerpt(goal.description)}</p>
        <p className="summary-meta">
          <span>{goal.category ?? 'No category'}</span>
          <span aria-hidden="true">·</span>
          <span>{formatDue(goal.dueDate)}</span>
          {chip && <span className={`chip ${chip.cls}`}>{chip.text}</span>}
        </p>
      </div>
      <button type="button" className="btn btn-secondary btn-sm" onClick={onEdit}>
        <Icon icon={pencilIcon} /> Edit
        <span className="sr-only"> goal {index + 1}</span>
      </button>
    </article>
  )
}
