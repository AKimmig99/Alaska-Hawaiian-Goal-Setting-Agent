import arrowLeftIcon from '@alaskaairux/icons/dist/icons/interface/arrow-left.mjs'
import { Icon } from './Icon'
import { useEffect, useRef } from 'react'
import { api } from '../api/client.ts'
import type { Persona, TeamGoal, TeamGroup } from '../api/types.ts'
import { useApiResource } from '../hooks/useApiResource.ts'
import { formatDate, formatDue } from '../lib/format.ts'

interface Props {
  leader: Persona
  personRef: string
  groups: TeamGroup[]
  /** Move focus to the heading once loaded (the person was just chosen). */
  takeFocus: boolean
  onFocused: () => void
}

/** S7, read-only: one person's submitted goals. Their drafts and revisions are never shown. */
export function TeamPersonGoals({ leader, personRef, groups, takeFocus, onFocused }: Props) {
  const { state, retry } = useApiResource(`${leader.id}:/team/people/${personRef}`, () => api.teamPerson(leader.id, personRef))
  const headingRef = useRef<HTMLHeadingElement>(null)

  useEffect(() => {
    if (state.status !== 'loading' && takeFocus) {
      headingRef.current?.focus()
      onFocused()
    }
  }, [state.status, takeFocus, onFocused])

  const back = (
    <a className="back-link" href="#/team">
      <Icon icon={arrowLeftIcon} /> All of your team
    </a>
  )

  if (state.status === 'loading') {
    return (
      <div className="team-detail">
        {back}
        <p className="status-line" role="status">
          Loading their goals…
        </p>
      </div>
    )
  }

  if (state.status === 'error') {
    return (
      <div className="team-detail">
        {back}
        {state.httpStatus === 404 ? (
          <div className="status-panel">
            <h2 ref={headingRef} tabIndex={-1} className="section-title">
              That person isn't in your team
            </h2>
            <a href="#/team">See all of your team</a>
          </div>
        ) : (
          <div className="status-panel" role="alert">
            <h2 ref={headingRef} tabIndex={-1} className="section-title">
              Couldn't load their goals
            </h2>
            <p>{state.message}</p>
            <button type="button" className="btn btn-secondary" onClick={retry}>
              Try again
            </button>
          </div>
        )}
      </div>
    )
  }

  const { person, goals, planYear, sourceLabel } = state.data
  const group = groups.find((g) => g.id === person.groupId)
  return (
    <div className="team-detail">
      {back}
      <div className="team-detail-head">
        <span className="avatar avatar-lg" aria-hidden="true">
          {person.initials}
        </span>
        <div>
          <h2 ref={headingRef} tabIndex={-1} className="section-title">
            {person.firstName} {person.lastName}'s {planYear} goals
          </h2>
          <p className="team-detail-sub">
            {person.roleTitle}
            {group ? ` · ${group.label}` : ''} <span className="chip chip-mock">{sourceLabel}</span>
          </p>
        </div>
      </div>
      <p className="list-lede">
        Read-only. {person.firstName} updates these in Career Runway. Any drafts {person.firstName} keeps in this app stay
        private to them.
      </p>
      {goals.length === 0 ? (
        <p className="filed-empty">
          {person.firstName} hasn't submitted any {planYear} goals in Career Runway yet.
        </p>
      ) : (
        <ol className="goals">
          {goals.map((g, i) => (
            <li key={g.ref}>
              <TeamGoalCard goal={g} index={i} />
            </li>
          ))}
        </ol>
      )}
    </div>
  )
}

function TeamGoalCard({ goal, index }: { goal: TeamGoal; index: number }) {
  return (
    <article className="team-goal" aria-labelledby={`team-goal-${goal.ref}`}>
      <p id={`team-goal-${goal.ref}`} className="eyebrow">
        Goal {index + 1}
      </p>
      <p className="summary-text">{goal.description}</p>
      <p className="team-goal-label">Measure of Success</p>
      <p className="team-goal-measure">{goal.measure || 'None'}</p>
      <p className="summary-meta">
        <span>{goal.category ?? 'No category'}</span>
        <span aria-hidden="true">·</span>
        <span className="chip">{goal.status}</span>
        <span aria-hidden="true">·</span>
        <span>{formatDue(goal.dueDate)}</span>
        <span aria-hidden="true">·</span>
        <span>Last changed {formatDate(goal.lastModified)}</span>
      </p>
      {goal.initiatives.length > 0 && (
        <p className="chip-row" aria-label="Initiatives">
          {goal.initiatives.map((x) => (
            <span key={x} className="chip chip-quiet">
              {x}
            </span>
          ))}
        </p>
      )}
    </article>
  )
}
