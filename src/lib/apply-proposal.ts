// Applying a coach draft to the person's goals. The product's core rule lives here: a draft only
// fills a goal that is truly empty (nothing chosen, nothing typed); otherwise it becomes a new
// goal. It never overwrites the person's work, never goes past the goal limit, and never saves.
// DOM-free.

import type { DraftProposal, FiledGoal } from '../api/types.ts'
import { PLAN_YEAR } from '../data/career-runway.ts'
import { emptyGoal, planEnd, planStart, sameContent, type GoalDraft } from './goal-form.ts'

export const MAX_GOALS = 5

export type ApplyPlan =
  | { kind: 'fill'; index: number }
  | { kind: 'add' }
  /** No empty goal to fill and no room for another. */
  | { kind: 'full' }

/** True when the person has not touched the goal at all. */
export function isUntouched(goal: GoalDraft): boolean {
  return goal.savedAt === null && sameContent(goal, emptyGoal(goal.id))
}

export function planApply(goals: readonly GoalDraft[], targetId: string | null): ApplyPlan {
  const index = goals.findIndex((g) => g.id === targetId)
  if (index >= 0 && isUntouched(goals[index])) return { kind: 'fill', index }
  return goals.length < MAX_GOALS ? { kind: 'add' } : { kind: 'full' }
}

/** What the "Use this draft" button says it will do. */
export function applyHint(goals: readonly GoalDraft[], targetId: string | null): string {
  const plan = planApply(goals, targetId)
  const index = goals.findIndex((g) => g.id === targetId)
  if (plan.kind === 'fill') return `Fills Goal ${plan.index + 1}. Nothing is saved until you choose Save.`
  if (plan.kind === 'full') return `You have ${MAX_GOALS} goals already. Clear or remove a goal first.`
  const keep = index >= 0 ? `; your Goal ${index + 1} stays as it is` : ''
  return `Adds it as a new goal${keep}. Nothing is saved until you choose Save.`
}

/** The editable fields a coach draft or a starting point brings with it. */
export type GoalFields = Pick<
  GoalDraft,
  'description' | 'measure' | 'category' | 'initiatives' | 'startDate' | 'dueDate' | 'status' | 'source' | 'proposalId'
>

/** The goals after applying these fields, and the id they landed on; null when there is no room. */
export function applyFields(
  goals: readonly GoalDraft[],
  fields: GoalFields,
  targetId: string | null,
  newId: () => string,
): { goals: GoalDraft[]; id: string } | null {
  const plan = planApply(goals, targetId)
  if (plan.kind === 'full') return null
  const copy = { ...fields, initiatives: [...fields.initiatives] }
  if (plan.kind === 'fill') {
    const id = goals[plan.index].id
    return { id, goals: goals.map((g, i) => (i === plan.index ? { ...g, ...copy } : g)) }
  }
  const id = newId()
  return { id, goals: [...goals, { ...emptyGoal(id), ...copy }] }
}

export function fieldsFromProposal(proposal: DraftProposal): GoalFields {
  return {
    description: proposal.description,
    measure: proposal.measure,
    category: proposal.category,
    initiatives: [...proposal.initiatives],
    startDate: proposal.startDate,
    dueDate: proposal.dueDate,
    status: proposal.status,
    source: 'coach',
    proposalId: proposal.draftId,
  }
}

/** The goals after applying the draft, and the id it landed on; null when there is no room. */
export function applyProposal(
  goals: readonly GoalDraft[],
  proposal: DraftProposal,
  targetId: string | null,
  newId: () => string,
): { goals: GoalDraft[]; id: string } | null {
  return applyFields(goals, fieldsFromProposal(proposal), targetId, newId)
}

/**
 * A past goal as the start of a new draft for this period: its words and picklist choices, with
 * this plan year's dates and a fresh status. The past goal itself is never changed.
 */
export function fieldsFromPast(past: FiledGoal): GoalFields {
  return {
    description: past.description,
    measure: past.measure,
    category: past.category,
    initiatives: [...past.initiatives],
    startDate: planStart(),
    dueDate: planEnd(),
    status: 'Not Started',
    source: 'self',
  }
}

/** The draft a starting point would fill: an untouched one, else none (it adds a new goal). */
export function startingPointTarget(goals: readonly GoalDraft[]): string | null {
  return goals.find(isUntouched)?.id ?? null
}

/** What "Use as a starting point" says it will do. */
export function startingPointHint(goals: readonly GoalDraft[]): string {
  const plan = planApply(goals, startingPointTarget(goals))
  if (plan.kind === 'fill') return `Copies it into Goal ${plan.index + 1}, which is empty. Nothing is saved until you choose Save.`
  if (plan.kind === 'full') return `You have ${MAX_GOALS} drafts already. Remove one first.`
  return `Copies it into this period's drafts as a new goal, with ${PLAN_YEAR} dates. Nothing is saved until you choose Save.`
}
