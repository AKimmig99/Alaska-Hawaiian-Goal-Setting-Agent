import saveIcon from '@alaskaairux/icons/dist/icons/interface/download.mjs'
import sparkleIcon from '@alaskaairux/icons/dist/icons/interface/sparkle-stroke.mjs'
import removeIcon from '@alaskaairux/icons/dist/icons/interface/minus-stroke.mjs'
import { Icon } from './Icon'
import type { ReactNode, RefObject } from 'react'
import type { FiledGoal } from '../api/types.ts'
import { STATUSES, type Status } from '../data/career-runway.ts'
import { COACH_OFF_NOTE } from '../lib/coach-availability.ts'
import { formatSavedTime } from '../lib/format.ts'
import { useCoachAvailable } from '../hooks/useCoachAvailable.ts'
import { checkLimit, missingForCareerRunway, saveBlockReason, type GoalDraft } from '../lib/goal-form.ts'
import { NO_CHANGES, REVISION_SAVED_SR, revisionBlockReason, revisionSavedText } from '../lib/revision.ts'
import { CategoryPicker } from './CategoryPicker.tsx'
import { FieldCounter } from './FieldCounter.tsx'
import { InitiativePicker } from './InitiativePicker.tsx'

export interface Notice {
  text: string
  tone: 'accent' | 'danger'
}

interface Props {
  goal: GoalDraft
  index: number
  dirty: boolean
  saving: boolean
  notice: Notice | null
  descriptionRef: RefObject<HTMLTextAreaElement | null>
  onChange: (patch: Partial<GoalDraft>) => void
  onSave: () => void
  onCoach: (trigger: HTMLButtonElement) => void
  onRemove: (() => void) | null
  children?: ReactNode
  /** A revision of a submitted goal: same fields and rules, plus "change something first". */
  revisionOf?: FiledGoal
}

const SOURCE_LABEL: Record<GoalDraft['source'], string | null> = {
  self: null,
  coach: 'Coach draft',
  'coach-edited': 'Coach draft, edited by you',
}

const COPY = {
  draft: { save: 'Save', coach: 'Help me write goals', remove: 'Remove' },
  revision: { save: 'Save revision', coach: 'Help me revise', remove: 'Discard revision' },
}

export function GoalEditor(props: Props) {
  const { goal, index, dirty, saving, notice, descriptionRef, onChange, onSave, onCoach, onRemove, children, revisionOf } = props
  const copy = COPY[revisionOf ? 'revision' : 'draft']
  const coachAvailable = useCoachAvailable()
  const base = `goal-${goal.id.replace(/[^A-Za-z0-9-]/g, '-')}`
  const block = revisionOf ? revisionBlockReason(revisionOf, goal) : saveBlockReason(goal)
  const unchanged = block === NO_CHANGES
  const overLimit = block !== null && !unchanged && goal.description.trim() !== ''
  const descOver = checkLimit(goal.description, 'description').state === 'over'
  const measureOver = checkLimit(goal.measure, 'measure').state === 'over'
  const missing = missingForCareerRunway(goal).filter((m) => m !== 'Goal Description')
  const source = SOURCE_LABEL[goal.source]

  const canSubmit = block === null && dirty && !saving
  let status: { text: string; tone: 'muted' | 'danger' | 'accent' } | null = null
  if (overLimit) status = { text: block, tone: 'danger' }
  else if (dirty && goal.description.trim() === '') status = { text: block ?? '', tone: 'muted' }
  else if (saving) status = { text: 'Saving…', tone: 'muted' }
  else if (dirty && notice) status = notice
  else if (dirty && unchanged) status = { text: NO_CHANGES, tone: 'muted' }
  else if (dirty) status = { text: 'Unsaved changes', tone: 'muted' }
  else if (goal.savedAt)
    status = {
      text: revisionOf
        ? revisionSavedText(formatSavedTime(goal.savedAt))
        : `Saved ${formatSavedTime(goal.savedAt)} · stays here until you enter it in Career Runway`,
      tone: 'muted',
    }
  else if (unchanged) status = { text: NO_CHANGES, tone: 'muted' }
  const savedSr = revisionOf ? REVISION_SAVED_SR : 'Saved here. It stays here until you enter it in Career Runway.'

  return (
    <article className="goal-editor" aria-labelledby={`${base}-title`}>
      <header className="editor-head">
        <h3 id={`${base}-title`} className="editor-title">
          {revisionOf ? 'Your revision' : `Goal ${index + 1}`}
        </h3>
        {source && <span className="chip chip-tint">{source}</span>}
        {onRemove && (
          <button type="button" className="btn btn-ghost btn-sm editor-remove" onClick={onRemove} disabled={saving}>
            <Icon icon={removeIcon} /> {copy.remove}
          </button>
        )}
      </header>

      <form
        className="editor-form"
        onSubmit={(e) => {
          e.preventDefault()
          if (canSubmit) onSave()
        }}
      >
        <div className="field">
          <div className="field-label-row">
            <label className="field-label" htmlFor={`${base}-desc`}>
              Goal Description <span className="required">Required</span>
            </label>
            <FieldCounter id={`${base}-desc-count`} text={goal.description} field="description" />
          </div>
          <textarea
            ref={descriptionRef}
            id={`${base}-desc`}
            className="field-input"
            rows={4}
            value={goal.description}
            aria-invalid={descOver}
            aria-describedby={`${base}-desc-count ${base}-desc-hint ${base}-desc-legal${notice && dirty ? ` ${base}-status-text` : ''}`}
            onChange={(e) => onChange({ description: e.target.value })}
          />
          <p id={`${base}-desc-hint`} className="field-hint">
            {goal.description.trim() === ''
              ? "Start with what you'll do and why it matters, e.g. “Develop…”, “Implement…”, “Maintain…”."
              : ''}
          </p>
          <p id={`${base}-desc-legal`} className="field-note">
            Career Runway runs Legal Scan on this field.
          </p>
        </div>

        <CategoryPicker name={`${base}-category`} value={goal.category} onChange={(category) => onChange({ category })} />

        <div className="field">
          <div className="field-label-row">
            <label className="field-label" htmlFor={`${base}-measure`}>
              Measure of Success <span className="required">Required</span>
            </label>
            <FieldCounter id={`${base}-measure-count`} text={goal.measure} field="measure" />
          </div>
          <textarea
            id={`${base}-measure`}
            className="field-input"
            rows={4}
            value={goal.measure}
            aria-invalid={measureOver}
            aria-describedby={`${base}-measure-count ${base}-measure-legal`}
            onChange={(e) => onChange({ measure: e.target.value })}
          />
          <p id={`${base}-measure-legal`} className="field-note">
            Career Runway runs Legal Scan on this field.
          </p>
        </div>

        <div className="field-row">
          <div className="field">
            <label className="field-label" htmlFor={`${base}-start`}>
              Start Date
            </label>
            <input
              id={`${base}-start`}
              type="date"
              className="field-input"
              value={goal.startDate}
              onChange={(e) => onChange({ startDate: e.target.value })}
            />
          </div>
          <div className="field">
            <label className="field-label" htmlFor={`${base}-due`}>
              Due Date
            </label>
            <input
              id={`${base}-due`}
              type="date"
              className="field-input"
              value={goal.dueDate}
              aria-describedby={`${base}-due-req`}
              onChange={(e) => onChange({ dueDate: e.target.value })}
            />
            {/* Below the input, so the three inputs in this row line up. */}
            <span id={`${base}-due-req`} className="required field-required">
              Required
            </span>
          </div>
          <div className="field">
            <label className="field-label" htmlFor={`${base}-status`}>
              Status
            </label>
            <select
              id={`${base}-status`}
              className="field-input"
              value={goal.status}
              onChange={(e) => onChange({ status: e.target.value as Status })}
            >
              {STATUSES.map((s) => (
                <option key={s} value={s}>
                  {s}
                </option>
              ))}
            </select>
          </div>
        </div>

        <InitiativePicker value={goal.initiatives} onChange={(initiatives) => onChange({ initiatives })} />

        <footer className="editor-actions">
          <div className="editor-buttons">
            <button
              type="submit"
              className="btn btn-primary"
              // aria-disabled, not disabled: focus stays on the button after Save, and the reason
              // it can't save is still reachable from it.
              aria-disabled={!canSubmit || undefined}
              aria-describedby={`${base}-status-text`}
            >
              <Icon icon={saveIcon} /> {copy.save}
            </button>
            {coachAvailable ? (
              <button type="button" className="btn btn-secondary" onClick={(e) => onCoach(e.currentTarget)}>
                <Icon icon={sparkleIcon} /> {copy.coach}
              </button>
            ) : (
              <span className="coach-off-note">{COACH_OFF_NOTE}</span>
            )}
          </div>
          {/* Not a live region: over-limit text would re-announce on every keystroke. The counters
              announce crossing the limit; the line below announces saves and notices. */}
          <p id={`${base}-status-text`} className={`editor-status tone-${status?.tone ?? 'muted'}`}>
            {status?.text ?? ''}
          </p>
          <p className="sr-only" aria-live="polite">
            {saving ? '' : dirty ? (notice?.text ?? '') : goal.savedAt ? savedSr : ''}
          </p>
          {goal.description.trim() !== '' && missing.length > 0 && (
            <p className="editor-missing">
              Career Runway also needs {missing.join(' and ')} before you can enter this goal there.
            </p>
          )}
        </footer>
      </form>
      {children}
    </article>
  )
}
