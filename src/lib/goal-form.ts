// The goal draft, shaped like Career Runway's Create Performance Goal form. DOM-free.

import {
  FIELD_LIMITS,
  PLAN_YEAR,
  type Category,
  type Initiative,
  type Status,
} from '../data/career-runway.ts'

export type GoalSource = 'self' | 'coach' | 'coach-edited'

export interface GoalDraft {
  id: string
  description: string
  category: Category | null
  measure: string
  startDate: string
  dueDate: string
  status: Status
  initiatives: Initiative[]
  source: GoalSource
  /** The coach proposal this goal came from (`DraftProposal.draftId`), sent back on save; none for a goal the person wrote. */
  proposalId?: string
  /** ISO timestamp of the last Save in this app. Saved here is not filed in Career Runway. */
  savedAt: string | null
}

export type LimitedField = keyof typeof FIELD_LIMITS

export const FIELD_LABELS: Record<LimitedField, string> = {
  description: 'Goal Description',
  measure: 'Measure of Success',
}

export function planStart(year: number = PLAN_YEAR): string {
  return `${year}-01-01`
}

export function planEnd(year: number = PLAN_YEAR): string {
  return `${year}-12-31`
}

export function emptyGoal(id: string): GoalDraft {
  return {
    id,
    description: '',
    category: null,
    measure: '',
    startDate: planStart(),
    dueDate: planEnd(),
    status: 'Not Started',
    initiatives: [],
    source: 'self',
    savedAt: null,
  }
}

export type LimitState = 'ok' | 'near' | 'over'

export interface LimitCheck {
  count: number
  max: number
  remaining: number
  state: LimitState
}

/** Character count against Career Runway's limit. "near" starts at 90% of the limit. */
export function checkLimit(text: string, field: LimitedField): LimitCheck {
  const max = FIELD_LIMITS[field]
  const count = [...text].length
  const state: LimitState = count > max ? 'over' : count >= max * 0.9 ? 'near' : 'ok'
  return { count, max, remaining: max - count, state }
}

/**
 * Why Save is blocked, or null if it is allowed. A description is needed; a measure is not
 * (drafts can be incomplete). Over-limit text blocks Save: never truncate silently.
 */
export function saveBlockReason(goal: GoalDraft): string | null {
  if (goal.description.trim() === '') return 'Add a Goal Description to save this draft.'
  for (const field of ['description', 'measure'] as const) {
    const c = checkLimit(goal[field], field)
    if (c.state === 'over') {
      const over = -c.remaining
      return `Shorten the ${FIELD_LABELS[field]} by ${over} character${over === 1 ? '' : 's'}. Career Runway accepts up to ${c.max}.`
    }
  }
  return dateBlockReason(goal.startDate, goal.dueDate)
}

/** Dates must sit near the plan year; anything else is almost certainly a typo. */
export const DATE_YEAR_MIN = PLAN_YEAR - 1
export const DATE_YEAR_MAX = PLAN_YEAR + 2

function dateReason(value: string, label: string): string | null {
  // Same order as _parse in backend/app/coach/goal_form.py: shape, then year range, then calendar.
  if (value === '') return null
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value)
  if (!m) return `${label} must be a date (YYYY-MM-DD).`
  const year = +m[1]
  if (year < DATE_YEAR_MIN || year > DATE_YEAR_MAX) return `${label} must fall between ${DATE_YEAR_MIN} and ${DATE_YEAR_MAX}.`
  const d = new Date(Date.UTC(year, +m[2] - 1, +m[3]))
  if (d.getUTCMonth() !== +m[2] - 1 || d.getUTCDate() !== +m[3]) return `${label} must be a date (YYYY-MM-DD).`
  return null
}

/** Why the dates block Save, or null. Mirrors date_block_reason in backend/app/coach/goal_form.py. */
export function dateBlockReason(startDate: string, dueDate: string): string | null {
  const reason = dateReason(startDate, 'Start Date') ?? dateReason(dueDate, 'Due Date')
  if (reason) return reason
  // ISO dates compare correctly as strings.
  if (startDate && dueDate && startDate > dueDate) return 'Start Date must be on or before Due Date.'
  return null
}

/** Required Career Runway fields still empty. Gentle guidance, not a block. */
export function missingForCareerRunway(goal: GoalDraft): string[] {
  const missing: string[] = []
  if (goal.description.trim() === '') missing.push('Goal Description')
  if (goal.measure.trim() === '') missing.push('Measure of Success')
  if (goal.dueDate === '') missing.push('Due Date')
  return missing
}

/**
 * True when two drafts match in everything the person can edit. Initiatives are a multiselect, so
 * they compare as a set: the picker puts them back in picklist order, and order means nothing.
 */
export function sameContent(a: GoalDraft, b: GoalDraft): boolean {
  const ia = new Set(a.initiatives)
  const ib = new Set(b.initiatives)
  return (
    a.description === b.description &&
    a.category === b.category &&
    a.measure === b.measure &&
    a.startDate === b.startDate &&
    a.dueDate === b.dueDate &&
    a.status === b.status &&
    ia.size === ib.size &&
    [...ia].every((i) => ib.has(i))
  )
}

export function isBlank(goal: GoalDraft): boolean {
  return goal.description.trim() === '' && goal.measure.trim() === ''
}
