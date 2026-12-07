import plusIcon from '@alaskaairux/icons/dist/icons/interface/plus-lg.mjs'
import { Icon } from './Icon'
import type { RefObject } from 'react'
import { ENTRY_DEADLINE } from '../data/career-runway.ts'
import { MAX_GOALS } from '../lib/apply-proposal.ts'
import { isBlank, type GoalDraft } from '../lib/goal-form.ts'
import { CoachNotes } from './CoachNotes.tsx'
import { GoalEditor, type Notice } from './GoalEditor.tsx'
import { GoalSummaryCard } from './GoalSummaryCard.tsx'

interface Props {
  goals: GoalDraft[]
  activeGoalId: string | null
  isDirty: (id: string) => boolean
  notices: Record<string, Notice>
  savingId: string | null
  notesFor: string | null
  personaId: string
  descriptionRef: RefObject<HTMLTextAreaElement | null>
  onActivate: (id: string) => void
  onChange: (id: string, patch: Partial<GoalDraft>) => void
  onSave: (id: string) => void
  onCoach: (id: string, trigger: HTMLButtonElement) => void
  onRemove: (id: string) => void
  onAdd: () => void
  onDismissNotes: () => void
}

export function GoalList(props: Props) {
  const { goals, activeGoalId, isDirty, notices, notesFor, descriptionRef } = props
  return (
    <section className="goal-list" aria-labelledby="goals-heading">
      <div className="list-head">
        <h2 id="goals-heading" className="section-title">
          Drafts
        </h2>
        <p className="list-count">Saved here, not in Career Runway. Enter each one there by {ENTRY_DEADLINE}.</p>
      </div>
      <ol className="goals">
        {goals.map((g, i) => (
          <li key={g.id}>
            {g.id === activeGoalId ? (
              <GoalEditor
                goal={g}
                index={i}
                dirty={isDirty(g.id)}
                saving={props.savingId === g.id}
                notice={notices[g.id] ?? null}
                descriptionRef={descriptionRef}
                onChange={(patch) => props.onChange(g.id, patch)}
                onSave={() => props.onSave(g.id)}
                onCoach={(el) => props.onCoach(g.id, el)}
                onRemove={goals.length > 1 || g.savedAt || !isBlank(g) ? () => props.onRemove(g.id) : null}
              >
                {notesFor === g.id && <CoachNotes personaId={props.personaId} goal={g} onDismiss={props.onDismissNotes} />}
              </GoalEditor>
            ) : (
              <GoalSummaryCard goal={g} index={i} dirty={isDirty(g.id)} onEdit={() => props.onActivate(g.id)} />
            )}
          </li>
        ))}
      </ol>
      {goals.length < MAX_GOALS ? (
        <button type="button" className="btn btn-secondary add-goal" onClick={props.onAdd}>
          <Icon icon={plusIcon} /> Add another goal
        </button>
      ) : (
        <p className="list-count">Five goals is the most this page holds.</p>
      )}
    </section>
  )
}

