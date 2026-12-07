import infoIcon from '@alaskaairux/icons/dist/icons/alert/information-stroke.mjs'
import { Icon } from './Icon'
import type { ReactNode } from 'react'
import type { CoachServingMode, Persona } from '../api/types.ts'
import { PersonaSwitcher } from './PersonaSwitcher.tsx'

interface Props {
  personaId: string
  onPersonaChange: (id: string) => void
  personas: readonly Persona[]
  /** The section links, for people leaders. */
  nav?: ReactNode
  /** "live" when the server runs the Claude coach (GOAL_COACH_MODE=live); "coach_off" when an admin turned it off. */
  coachMode?: CoachServingMode
}

export function AppHeader({ personaId, onPersonaChange, personas, nav, coachMode = 'scripted' }: Props) {
  return (
    <header className="site-header">
      <div className="header-bar">
        <div className="lockup">
          <img className="lockup-logo" src="/alaska-logo.svg" alt="Alaska Airlines" width="72" height="22" />
          <span className="lockup-rule" aria-hidden="true" />
          <span className="lockup-word">Goal Coach</span>
        </div>
        <div className="header-controls">
          <PersonaSwitcher personas={personas} value={personaId} onChange={onPersonaChange} />
        </div>
      </div>
      {nav}
      <p className="demo-strip">
        <Icon icon={infoIcon} />
        <span>
          {coachMode === 'live'
            ? 'Demo · AI coach (Claude), suggestions only · people are illustrative · Career Runway goals are mock data'
            : coachMode === 'coach_off'
              ? 'Demo · goal coach turned off · people are illustrative · Career Runway goals are mock data'
              : 'Demo · scripted coach, no AI model · people are illustrative · Career Runway goals are mock data'}
        </span>
      </p>
    </header>
  )
}
