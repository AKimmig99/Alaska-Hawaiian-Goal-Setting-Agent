import { useCallback, useState } from 'react'
import { api } from '../api/client.ts'
import type { Persona } from '../api/types.ts'
import { PLAN_YEAR, planName } from '../data/career-runway.ts'
import { useApiResource } from '../hooks/useApiResource.ts'
import { SupportDisclosure } from './SupportDisclosure.tsx'
import { TeamPersonGoals } from './TeamPersonGoals.tsx'
import { TeamRoster } from './TeamRoster.tsx'

interface Props {
  leader: Persona
  personRef: string | null
}

/** S6 roster and S7 read-only review. Two panes on wide screens; list, then detail, on narrow ones. */
export function TeamGoalsPage({ leader, personRef }: Props) {
  const { state, retry } = useApiResource(`${leader.id}:/team`, () => api.team(leader.id))

  // Focus the person's heading when they're chosen here, not when the page first loads on a deep link.
  const [seenRef, setSeenRef] = useState(personRef)
  const [focusDetail, setFocusDetail] = useState(false)
  if (seenRef !== personRef) {
    setSeenRef(personRef)
    setFocusDetail(personRef !== null)
  }
  const focused = useCallback(() => setFocusDetail(false), [])

  return (
    <>
      <div className="page-head">
        <p className="eyebrow">{planName()} · My team</p>
        <h1 className="page-title" tabIndex={-1}>
          Your team's {PLAN_YEAR} goals
        </h1>
        <p className="page-sub">
          Goals your team has submitted in Career Runway. Read-only: each person updates their own goals there.
        </p>
        <p className="chip-row">
          <span className="chip chip-mock">Mock Career Runway data</span>
        </p>
      </div>

      <SupportDisclosure />

      {state.status === 'loading' && (
        <p className="status-line" role="status">
          Loading your team…
        </p>
      )}
      {state.status === 'error' && (
        <div className="status-panel" role="alert">
          <h2 className="section-title">Couldn't load your team</h2>
          <p>{state.message}</p>
          <button type="button" className="btn btn-secondary" onClick={retry}>
            Try again
          </button>
        </div>
      )}
      {state.status === 'ready' && (
        <div className="team-layout" data-has-person={personRef ? 'true' : 'false'}>
          <div className="team-roster-pane">
            <TeamRoster team={state.data} selected={personRef} />
          </div>
          <div className="team-detail-pane">
            {personRef ? (
              <TeamPersonGoals
                key={personRef}
                leader={leader}
                personRef={personRef}
                groups={state.data.groups}
                takeFocus={focusDetail}
                onFocused={focused}
              />
            ) : (
              <p className="team-placeholder">Choose someone to see their goals.</p>
            )}
          </div>
        </div>
      )}
    </>
  )
}
