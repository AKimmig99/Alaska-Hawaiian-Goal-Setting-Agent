// The browser's only network calls: its own /api, same origin. The persona header is the demo's
// stand-in for sign-in (backend/app/identity.py); once the person is signed in (OIDC, a `__Host-` cookie the
// browser sends by itself) it is never sent, because the server refuses it. Every request carries the custom
// CSRF header the server requires on state-changing requests while sign-in is configured (backend/app/guard.py).

import type { GoalDraft } from '../lib/goal-form.ts'
import type {
  AdminCoachMode,
  CareerRunwayGoals,
  CoachServingMode,
  CoachEvent,
  CoachSession,
  ConnectorStatus,
  GoalPatternsResponse,
  Grounding,
  ObservationsResponse,
  PersonasResponse,
  Me,
  RevisionDraft,
  RoleContextCard,
  TeamInsights,
  TeamPersonResponse,
  TeamResponse,
} from './types.ts'

export class ApiError extends Error {
  readonly status: number
  constructor(status: number, detail: string) {
    super(detail)
    this.status = status
  }
}

export const CSRF_HEADER = 'X-Goal-Coach-CSRF'

let signedIn = false
/** True once /api/me says the person is signed in: from then on the demo persona header is not sent. */
export function setSignedIn(value: boolean) {
  signedIn = value
}

async function apiFetch<T>(personaId: string | null, path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers)
  if (personaId && !signedIn) headers.set('X-Demo-Persona', personaId)
  headers.set(CSRF_HEADER, '1')
  if (init.body) headers.set('Content-Type', 'application/json')
  let res: Response
  try {
    res = await fetch(`/api${path}`, { ...init, headers, credentials: 'same-origin' })
  } catch {
    throw new ApiError(0, "The demo server couldn't be reached.")
  }
  if (res.status === 204) return undefined as T
  const body = (await res.json().catch(() => null)) as { detail?: unknown } | null
  if (!res.ok) {
    // FastAPI validation errors come as a list; show the first message rather than a generic one.
    const first = Array.isArray(body?.detail) ? body.detail[0]?.msg : null
    const detail = typeof body?.detail === 'string' ? body.detail : typeof first === 'string' ? first : 'Something went wrong. Try again.'
    throw new ApiError(res.status, detail)
  }
  return body as T
}

const json = (value: unknown) => JSON.stringify(value)

/** The coach proposal's id, sent back on save so the audit log can link the goal to it. A goal the person wrote sends none. */
export const proposalIdToSend = (goal: GoalDraft): string | undefined => (goal.source === 'self' ? undefined : goal.proposalId)

export const api = {
  /** Who is signed in, or that sign-in isn't configured (the demo persona picker is then the identity). */
  me: () => apiFetch<Me>(null, '/me'),

  /** Ends the server session and the SuccessFactors tokens; the reply may name the provider's sign-out page. */
  logout: () => apiFetch<{ endSessionUrl: string | null }>(null, '/auth/logout', { method: 'POST' }),

  personas: () => apiFetch<PersonasResponse>(null, '/personas'),

  /** The kill switch, for an admin (404 unless sign-in and GOAL_COACH_ADMIN_GROUP are configured, 403 for anyone else). */
  adminCoachMode: () => apiFetch<AdminCoachMode>(null, '/admin/coach-mode'),

  /** Turns the coach on (AI or scripted) or off for everyone. Audited by the server. */
  setAdminCoachMode: (mode: CoachServingMode) => apiFetch<AdminCoachMode>(null, '/admin/coach-mode', { method: 'POST', body: json({ mode }) }),

  /** The role card's job title (SuccessFactors) and the matched role description. */
  roleContext: (personaId: string) => apiFetch<RoleContextCard>(personaId, '/role-context'),

  drafts: (personaId: string) => apiFetch<{ drafts: GoalDraft[] }>(personaId, '/drafts').then((r) => r.drafts),

  /** `order` is every saved goal's id in screen order (this one included), so saved order matches the page. */
  saveDraft: (personaId: string, goal: GoalDraft, order: string[]) =>
    apiFetch<GoalDraft>(personaId, `/drafts/${goal.id}`, {
      method: 'PUT',
      body: json({
        description: goal.description,
        category: goal.category,
        measure: goal.measure,
        startDate: goal.startDate,
        dueDate: goal.dueDate,
        status: goal.status,
        initiatives: goal.initiatives,
        source: goal.source,
        draftId: proposalIdToSend(goal),
        position: Math.max(0, order.indexOf(goal.id)),
        order,
      }),
    }),

  /** Submitted goals (mock Career Runway data, read-only) with the person's own revisions. */
  careerRunwayGoals: (personaId: string) => apiFetch<CareerRunwayGoals>(personaId, '/career-runway/goals'),

  /** Saves a revision here only. The goal in Career Runway is not changed. */
  saveRevision: (personaId: string, ref: string, goal: GoalDraft) =>
    apiFetch<RevisionDraft>(personaId, `/career-runway/goals/${encodeURIComponent(ref)}/revision`, {
      method: 'PUT',
      body: json({
        description: goal.description,
        category: goal.category,
        measure: goal.measure,
        startDate: goal.startDate,
        dueDate: goal.dueDate,
        status: goal.status,
        initiatives: goal.initiatives,
        source: goal.source,
        draftId: proposalIdToSend(goal),
      }),
    }),

  /** Goals the person has come back to across periods. Only ever their own. */
  goalPatterns: (personaId: string) => apiFetch<GoalPatternsResponse>(personaId, '/career-runway/patterns'),

  discardRevision: (personaId: string, ref: string) =>
    apiFetch<void>(personaId, `/career-runway/goals/${encodeURIComponent(ref)}/revision`, { method: 'DELETE' }),

  deleteDraft: (personaId: string, id: string) => apiFetch<void>(personaId, `/drafts/${id}`, { method: 'DELETE' }),

  // Sends the persona header like every write, so a cross-site form post can't trigger it.
  resetDemo: (personaId: string) => apiFetch<void>(personaId, '/demo/reset', { method: 'POST' }),

  /** A goal-coach session, or with `reflectOn` (a pattern id) the "Talk it through" reflection. */
  createSession: (personaId: string, reflectOn: string | null = null) =>
    apiFetch<{ session: CoachSession }>(personaId, '/coach/sessions', {
      method: 'POST',
      ...(reflectOn ? { body: json({ reflectOn }) } : {}),
    }).then((r) => r.session),

  sendEvent: (personaId: string, sessionId: string, event: CoachEvent, pace: 'normal' | 'reduced') =>
    apiFetch<{ session: CoachSession; changed: boolean }>(personaId, `/coach/sessions/${sessionId}/events`, {
      method: 'POST',
      body: json({ event, pace }),
    }),

  /** A people leader's team: roster and submitted-goal counts (mock Career Runway data). */
  team: (personaId: string) => apiFetch<TeamResponse>(personaId, '/team'),

  /** One person's submitted goals, read-only. Their drafts and revisions are never included. */
  teamPerson: (personaId: string, ref: string) =>
    apiFetch<TeamPersonResponse>(personaId, `/team/people/${encodeURIComponent(ref)}`),

  teamInsights: (personaId: string) => apiFetch<TeamInsights>(personaId, '/team/insights'),

  /** What the person's goals can connect to: enterprise plan and their division's and team's goals. */
  grounding: (personaId: string) => apiFetch<Grounding>(personaId, '/grounding'),

  /** Per connector: mock or live, and when its snapshot was last refreshed. */
  connectorsStatus: () => apiFetch<{ connectors: ConnectorStatus[] }>(null, '/connectors/status').then((r) => r.connectors),

  observations: (personaId: string, goal: GoalDraft) =>
    apiFetch<ObservationsResponse>(personaId, '/observations', {
      method: 'POST',
      body: json({
        description: goal.description,
        measure: goal.measure,
        dueDate: goal.dueDate,
        category: goal.category,
        initiatives: goal.initiatives,
      }),
    }),
}
