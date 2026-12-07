import type { RefObject } from 'react'
import { PLAN_YEAR } from '../data/career-runway.ts'
import type { CareerRunwayApi } from '../hooks/useCareerRunway.ts'
import type { GoalDraft } from '../lib/goal-form.ts'
import type { Notice } from './GoalEditor.tsx'
import { RevisionEditor } from './RevisionEditor.tsx'
import { SubmittedGoalCard } from './SubmittedGoalCard.tsx'

interface Props {
  filed: CareerRunwayApi
  activeRef: string | null
  savingRef: string | null
  notices: Record<string, Notice>
  descriptionRef: RefObject<HTMLTextAreaElement | null>
  onRevise: (ref: string, trigger: HTMLButtonElement) => void
  onChange: (ref: string, patch: Partial<GoalDraft>) => void
  onSave: (ref: string) => void
  onCoach: (ref: string, trigger: HTMLButtonElement) => void
  onDiscard: (ref: string) => void
  onClose: (ref: string) => void
}

/** S0: goals already submitted this period. Mock Career Runway data, labelled as such everywhere. */
export function FiledGoals({ filed, activeRef, savingRef, notices, descriptionRef, ...on }: Props) {
  const goals = filed.current?.goals ?? []
  const n = filed.submittedCount
  return (
    <section className="filed-section" aria-labelledby="filed-heading">
      <div className="list-head">
        <h2 id="filed-heading" className="section-title">
          Submitted for {PLAN_YEAR} <span className="chip chip-mock">{filed.sourceLabel}</span>
        </h2>
      </div>
      <p className="list-lede">Demo data, not read from Career Runway. These stand in for goals you've already submitted there.</p>
      {filed.status === 'loading' && (
        <p className="status-line" role="status">
          Loading goals from Career Runway (mock data)…
        </p>
      )}
      {filed.status === 'error' && (
        <div className="status-panel" role="alert">
          <p>Couldn't load your goals from Career Runway (mock data), so submitted and past goals aren't shown. Your drafts below are unaffected.</p>
          <button type="button" className="btn btn-secondary btn-sm" onClick={filed.reload}>
            Try again
          </button>
        </div>
      )}
      {filed.status === 'ready' && (
        <>
          <p className="list-count filed-count">
            Career Runway asks for three goals. You have {n} there (mock data).
            {n < 3 ? " Drafts and revisions here don't count toward it." : ''}
          </p>
          {goals.length === 0 ? (
            <p className="panel-empty filed-empty">
              Nothing submitted for {PLAN_YEAR} in Career Runway yet (mock data). Career Runway asks for three goals; drafts
              here don't count until you enter them there.
            </p>
          ) : (
            <ol className="goals">
              {goals.map((g, i) => {
                const revision = filed.revision(g.ref)
                return (
                  <li key={g.ref}>
                    {g.ref === activeRef && revision ? (
                      <RevisionEditor
                        filed={g}
                        index={i}
                        revision={revision}
                        dirty={filed.isDirty(g.ref)}
                        saving={savingRef === g.ref}
                        notice={notices[g.ref] ?? null}
                        descriptionRef={descriptionRef}
                        onChange={(patch) => on.onChange(g.ref, patch)}
                        onSave={() => on.onSave(g.ref)}
                        onCoach={(el) => on.onCoach(g.ref, el)}
                        onDiscard={() => on.onDiscard(g.ref)}
                        onClose={() => on.onClose(g.ref)}
                      />
                    ) : (
                      <SubmittedGoalCard
                        goal={g}
                        index={i}
                        dirty={filed.isDirty(g.ref)}
                        onRevise={(el) => on.onRevise(g.ref, el)}
                      />
                    )}
                  </li>
                )
              })}
            </ol>
          )}
        </>
      )}
    </section>
  )
}
