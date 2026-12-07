// The JSON the backend speaks (backend/app/api/schemas.py). Hand-written: keep the two in step.
// DOM-free, so src/lib can import these types.

import type { Category, Initiative, Status } from '../data/career-runway.ts'

import type { GoalDraft } from '../lib/goal-form.ts'

export type { GoalDraft }

export type RoleFamily = 'data-engineering' | 'people-hr' | 'commercial-sales'

export interface Persona {
  id: string
  firstName: string
  lastName: string
  initials: string
  roleTitle: string
  roleFamily: RoleFamily
  /** From the HR profile: shown on the role card only. The coach talks about stage, never step. */
  careerStep: string
  careerStage: string
  /** "Core" */
  careerStageName: string
  /** "Core stage" */
  careerStageLabel: string
  division: string
  team: string
  base: string
  manager: { firstName: string; lastName: string; title: string }
  /** Shown on the role card, e.g. "Illustrative role content: not Talent-approved." for the drafted people-hr and commercial-sales families. */
  illustrativeNote: string | null
  /** A people leader: also sees the Team goals and Team insights tabs. */
  hasTeam: boolean
}

/** GET /api/me: who is signed in. `signInConfigured: false` means the demo's persona picker is the identity. */
export interface Me {
  signInConfigured: boolean
  authenticated: boolean
  userId: string | null
  name: string | null
  /** A signed-in member of the admin group (GOAL_COACH_ADMIN_GROUP): sees the Admin tab. */
  admin: boolean
}

export interface PersonasResponse {
  defaultPersonaId: string
  personas: Persona[]
  /** Which coach the server runs (GOAL_COACH_MODE and the kill switch). "live" is Claude, labelled as AI;
   *  "coach_off" means an admin turned the coach off: nobody can use it and no model call is made. */
  coachMode: CoachServingMode
}

export type CoachServingMode = 'scripted' | 'live' | 'coach_off'

/** The kill switch's value: a coach mode, or "off" (whole-app maintenance, set by an operator only). */
export type SwitchMode = CoachServingMode | 'off'

/** GET and POST /api/admin/coach-mode: the kill switch as an admin sees it. */
export interface AdminCoachMode {
  /** The stored switch (or the startup default when it was never set). */
  mode: SwitchMode
  /** What this server serves now. Other servers follow within about 30 seconds. */
  serving: SwitchMode
  /** Whether this deployment is configured for the AI coach at all (GOAL_COACH_MODE=live). */
  liveConfigured: boolean
  updatedAt: string | null
}

/** GET /api/role-context: the role card's title and which role description matched. Titles and a date only. */
export interface RoleContextCard {
  /** The SuccessFactors job title; the HR profile's when SuccessFactors could not be read. */
  title: string
  titleSource: 'successfactors' | 'profile'
  roleDescription: { title: string; date: string } | null
  match: 'matched' | 'unmatched'
  via: 'exact' | 'alias' | null
}

export type CoachStep =
  | 'intro'
  | 'workType'
  | 'workDetail'
  | 'focus'
  | 'focusDetail'
  | 'measure'
  | 'draft'
  // The "Talk it through" reflection on a goal the person has come back to.
  | 'reflectProgress'
  | 'reflectFollowUp'
  | 'reflectNext'
  | 'reflectDone'

/** "goal": draft a goal. "reflect": talk through a goal the person has come back to. */
export type CoachMode = 'goal' | 'reflect'

export type CoachEvent =
  | { type: 'start' }
  | { type: 'choose'; optionId: string }
  | { type: 'chooseMany'; optionIds: string[] }
  | { type: 'text'; text: string }
  | { type: 'regenerate' }
  | { type: 'revise' }
  | { type: 'restart' }

export interface CoachMessage {
  id: string
  role: 'coach' | 'user'
  text: string
}

export interface PromptOption {
  id: string
  label: string
  description?: string
  /** e.g. "Common for your role" */
  tag?: string
}

export interface CoachPrompt {
  question: string
  kind: 'single' | 'multi' | 'cards'
  options: PromptOption[]
  /** For "multi": the most the person can pick. */
  max?: number
  allowText: boolean
  textPlaceholder: string
  /** The longest free-text answer the coach accepts. */
  textMax?: number
}

export interface SmartObservation {
  letter: string
  name: string
  /** Alaska's definition, verbatim. */
  definition: string
  status: 'present' | 'worth-a-look'
  note: string
}

export interface DraftProposal {
  description: string
  measure: string
  category: Category
  initiatives: Initiative[]
  startDate: string
  dueDate: string
  status: Status
  sizingNote: string | null
  smart: SmartObservation[]
  provenance: string[]
  variant: number
  variantCount: number
  /** claude_live: drafted by the live Claude coach, labelled as AI wherever it shows. */
  generatedBy: 'scripted_stub' | 'claude_live'
  /** A random id the server minted when it made this proposal. Echoed back when the goal is saved. */
  draftId?: string
}

export interface CoachSession {
  /** Empty until the server has created the session. */
  id: string
  personaId: string
  step: CoachStep
  variant: number
  transcript: CoachMessage[]
  prompt: CoachPrompt | null
  proposal: DraftProposal | null
  mode: CoachMode
  /** Set in reflect mode. `targetRef` is the submitted goal a next step would revise, if any. */
  reflection: { threadId: string; targetRef: string | null; planYears: number[] } | null
  /** Present only on live-coach sessions (GOAL_COACH_MODE=live). */
  coach?: 'live'
}

/** One goal in a pattern, with the character spans of the words it shares with the others. */
export interface PatternGoal {
  ref: string
  planYear: number
  planName: string
  description: string
  status: Status
  current: boolean
  highlights: [number, number][]
}

/** Goals that look alike across periods. Matched on wording only, so it can be wrong. */
export interface GoalPattern {
  id: string
  topic: string | null
  planYears: number[]
  consecutive: number
  strength: 'strong' | 'gentle'
  currentRef: string | null
  sharedWords: string[]
  goals: PatternGoal[]
}

/** Where submitted goals came from: the SuccessFactors connector, mock unless configured live. */
export type GoalSource = 'mock' | 'successfactors'

export interface GoalPatternsResponse {
  source: GoalSource
  sourceLabel: string
  basis: string
  threads: GoalPattern[]
}

export interface ObservationsResponse {
  observations: SmartObservation[]
  closing: string
}

/** The person's own edit of a submitted goal. Saved here only; never sent to Career Runway. */
export interface RevisionDraft extends GoalDraft {
  revisesRef: string
}

/** A goal already submitted in Career Runway. In this demo it is mock data, read-only. */
export interface FiledGoal {
  ref: string
  planYear: number
  planName: string
  description: string
  category: Category | null
  measure: string
  startDate: string
  dueDate: string
  status: Status
  /** Always empty from SuccessFactors: it documents no Initiatives property. */
  initiatives: Initiative[]
  /** SuccessFactors' lastModified date. It records no submitted date. */
  lastModified: string
  planId: number
  /** Only ever set for the current period. */
  revision: RevisionDraft | null
}

export interface FiledPeriod {
  planYear: number
  planName: string
  current: boolean
  goals: FiledGoal[]
}

export interface CareerRunwayGoals {
  source: GoalSource
  sourceLabel: string
  currentPlanYear: number
  periods: FiledPeriod[]
}

// ---- Team views (/api/team). Read-only; built from submitted goals only (CON15). ----

export interface TeamPerson {
  ref: string
  firstName: string
  lastName: string
  initials: string
  roleTitle: string
  groupId: string
  submittedGoals: number
  /** Also one of the demo people in the header (Noor, Imani, Tamsin). */
  demoPersona: boolean
}

export interface TeamGroup {
  id: string
  label: string
  people: number
}

interface TeamEnvelope {
  source: GoalSource
  sourceLabel: string
  planYear: number
  planName: string
}

export interface TeamResponse extends TeamEnvelope {
  /** What groups the team: SuccessFactors' department. */
  groupLabel: string
  groups: TeamGroup[]
  people: TeamPerson[]
}

/** A submitted goal as a leader sees it: never the person's drafts or revisions. */
export type TeamGoal = Omit<FiledGoal, 'revision' | 'planId'>

export interface TeamPersonResponse extends TeamEnvelope {
  person: TeamPerson
  goals: TeamGoal[]
}


export interface HeatmapColumn {
  id: string
  label: string
  people: number | null
  /** Set when the whole group is too small to show. */
  hidden: 'group-too-small' | null
}

export interface HeatmapCell {
  columnId: string
  people: number | null
  share: number | null
  /** One marker whatever the reason, so it narrows nothing. */
  hidden: boolean
}

export interface HeatmapRow {
  theme: { id: string; label: string; description: string }
  cells: HeatmapCell[]
}

export interface FocusItem {
  themeId: string
  label: string
  people: number
  total: number
  share: number
  text: string
}

export interface TeamInsights {
  planYear: number
  planName: string
  basis: 'people'
  minPeople: number
  tooSmall: boolean
  columns: HeatmapColumn[]
  rows: HeatmapRow[]
  focus: FocusItem[]
  /** The leader's division and team goals: unit-level, never per person. */
  teamGoals: UnitGoals
}

// ---- Grounding (/api/grounding) and connector status (/api/connectors/status). ----

/** One connector, as the status endpoint describes it. Never hosts, ids or tokens. */
export interface ConnectorStatus {
  id: 'successfactors' | 'smartsheet' | 'graph'
  source: string
  what: string
  mode: 'mock' | 'live'
  /** e.g. "Smartsheet · mock" */
  label: string
  lastRefreshed: string | null
  sourceModified: string | null
  stale: boolean
  read: 'per request' | 'snapshot'
}

export interface Milestone {
  ref: string
  title: string
  quarter: string | null
  due: string | null
  statusLabel: string | null
}

/** An L1 initiative from the enterprise plan, in the person's division. */
export interface EnterpriseInitiative {
  ref: string
  title: string
  description: string | null
  division: string | null
  accountableRole: string | null
  statusLabel: string | null
  finish: string | null
  milestones: Milestone[]
}

export interface EnterpriseOutcome {
  ref: string
  title: string
  measure: string | null
  accountableRole: string | null
  statusLabel: string | null
  initiatives: EnterpriseInitiative[]
}

export interface EnterpriseGoals {
  available: boolean
  mock?: boolean
  planYear?: number
  outcomes: EnterpriseOutcome[]
  rejectedRows: number
}

export interface UnitGoal {
  level: 'division' | 'team'
  division: string
  team: string | null
  title: string
  description: string | null
  initiative: string | null
  enterpriseOutcome: string | null
  lastReviewed: string | null
  sourceUrl: string | null
}

export interface UnitGoals {
  available: boolean
  mock?: boolean
  planYear?: number
  goals: UnitGoal[]
  sourceModified?: string | null
}

export interface Grounding {
  division: string
  team: string
  enterprise: EnterpriseGoals
  teamGoals: UnitGoals
  sources: ConnectorStatus[]
}
