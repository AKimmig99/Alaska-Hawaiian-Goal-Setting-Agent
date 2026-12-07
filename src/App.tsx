import { useCallback, useEffect, useRef, useState } from 'react'
import type { CoachServingMode, Persona, PersonasResponse, SwitchMode } from './api/types.ts'
import { api } from './api/client.ts'
import { AdminPage } from './components/AdminPage.tsx'
import { AppHeader } from './components/AppHeader.tsx'
import { MyGoalsPage } from './components/MyGoalsPage.tsx'
import { SectionNav } from './components/SectionNav.tsx'
import { SiteFooter } from './components/SiteFooter.tsx'
import { TeamGoalsPage } from './components/TeamGoalsPage.tsx'
import { TeamInsightsPage } from './components/TeamInsightsPage.tsx'
import { useCareerRunway } from './hooks/useCareerRunway.ts'
import { CoachAvailableContext } from './hooks/useCoachAvailable.ts'
import { useCoachSession } from './hooks/useCoachSession.ts'
import { useGoalDrafts } from './hooks/useGoalDrafts.ts'
import { clearPatternDismissals } from './hooks/useGoalPatterns.ts'
import { useHashRoute } from './hooks/useHashRoute.ts'
import { usePersonas } from './hooks/usePersonas.ts'
import { coachAvailable } from './lib/coach-availability.ts'
import { prefKeys } from './lib/prefs.ts'
import { viewTitle } from './lib/routes.ts'

function readPref(key: string): string | null {
  try {
    return window.localStorage.getItem(key)
  } catch {
    return null
  }
}

function writePref(key: string, value: string) {
  try {
    window.localStorage.setItem(key, value)
  } catch {
    // Private mode or storage disabled: the preference just won't persist.
  }
}

export default function App() {
  const personas = usePersonas()
  if (personas.status !== 'ready') {
    return (
      <main id="main" className="page page-status">
        {personas.status === 'loading' ? (
          <p className="status-line" role="status">
            Loading the demo…
          </p>
        ) : (
          <div className="status-panel" role="alert">
            <h1 className="section-title">The demo server isn't answering</h1>
            <p>
              Start it with <code>npm run dev</code> (API and web together), then try again.
            </p>
            <button type="button" className="btn btn-primary" onClick={personas.retry}>
              Try again
            </button>
          </div>
        )}
      </main>
    )
  }

  return <GoalCoach data={personas.data} signedIn={personas.signedIn} admin={personas.admin} />
}

interface CoachProps {
  data: PersonasResponse
  signedIn: boolean
  /** Sees the Admin tab (the goal coach controls). The server checks the admin group on every admin request. */
  admin: boolean
}

function pickPersona(data: PersonasResponse, id: string | null): Persona {
  return data.personas.find((p) => p.id === id) ?? data.personas.find((p) => p.id === data.defaultPersonaId) ?? data.personas[0]
}

function GoalCoach({ data, signedIn, admin }: CoachProps) {
  const [personaId, setPersonaId] = useState(() => pickPersona(data, readPref(prefKeys.persona)).id)
  const persona = pickPersona(data, personaId)
  // Per-person state lives in these hooks, so switching person keeps unsaved work in memory.
  const drafts = useGoalDrafts(persona.id)
  const filed = useCareerRunway(persona.id)
  const coach = useCoachSession(persona)
  // Bumped by Reset demo: remounts the page so its own state (notices, open editors) clears too.
  const [resetKey, setResetKey] = useState(0)

  // The kill switch as this page knows it: from /api/personas at load, and from the admin page when an admin changes it.
  const [coachMode, setCoachMode] = useState<CoachServingMode>(data.coachMode)
  const followSwitch = useCallback((serving: SwitchMode) => {
    if (serving !== 'off') setCoachMode(serving) // "off" (maintenance) never reaches a loaded page's coach
  }, [])

  const [view, navigate] = useHashRoute(persona.hasTeam, admin)

  useEffect(() => writePref(prefKeys.persona, persona.id), [persona.id])

  // Switching to another leader while looking at someone on the old team: back to the roster.
  const changePersona = (id: string) => {
    if (view.kind === 'team' && view.personRef) navigate({ kind: 'team', personRef: null }, true)
    setPersonaId(id)
  }

  // On a change of view (not on first load, not on a persona switch): title, top of page, focus the h1.
  const shown = useRef({ kind: view.kind, persona: persona.id })
  const title = viewTitle(view)
  useEffect(() => {
    document.title = title
    const prev = shown.current
    shown.current = { kind: view.kind, persona: persona.id }
    if (prev.kind === view.kind || prev.persona !== persona.id) return
    window.scrollTo({ top: 0, behavior: 'instant' })
    document.querySelector<HTMLElement>('#main h1')?.focus({ preventScroll: true })
  }, [title, view.kind, persona.id])

  const resetDemo = async () => {
    if (!window.confirm('Reset the demo? This clears saved drafts, revisions and coach conversations for every demo person.')) return
    const failed = await drafts.resetDemo()
    if (failed) {
      window.alert(failed)
      return
    }
    filed.resetLocal()
    coach.reset()
    clearPatternDismissals()
    setResetKey((k) => k + 1)
  }

  // Ends the server session and the SuccessFactors tokens, then the provider's own session if it has a sign-out page.
  const signOut = async () => {
    try {
      const { endSessionUrl } = await api.logout()
      window.location.assign(endSessionUrl ?? '/')
    } catch {
      window.alert("Couldn't sign you out. Try again.")
    }
  }

  return (
    <>
      <a className="skip-link" href="#main">
        Skip to content
      </a>
      <AppHeader
        personas={data.personas}
        personaId={persona.id}
        onPersonaChange={changePersona}
        nav={persona.hasTeam || admin ? <SectionNav current={view.kind} team={persona.hasTeam} admin={admin} /> : undefined}
        // "AI coach" only while the goal coach is live: after a handover to the scripted coach the
        // session drops its `coach: "live"` marker, and the header follows the dialog's badge.
        coachMode={
          coachMode === 'coach_off'
            ? 'coach_off'
            : coachMode === 'live' && (coach.session.id === '' || coach.session.coach === 'live')
              ? 'live'
              : 'scripted'
        }
      />
      <CoachAvailableContext.Provider value={coachAvailable(coachMode)}>
        <main id="main" className="page" tabIndex={-1}>
          {view.kind === 'goals' && <MyGoalsPage key={resetKey} persona={persona} drafts={drafts} filed={filed} coach={coach} />}
          {view.kind === 'team' && <TeamGoalsPage key={persona.id} leader={persona} personRef={view.personRef} />}
          {view.kind === 'insights' && <TeamInsightsPage key={persona.id} leader={persona} />}
          {view.kind === 'admin' && <AdminPage onServing={followSwitch} />}
        </main>
      </CoachAvailableContext.Provider>
      <SiteFooter onReset={resetDemo} onSignOut={signedIn ? signOut : undefined} />
    </>
  )
}
