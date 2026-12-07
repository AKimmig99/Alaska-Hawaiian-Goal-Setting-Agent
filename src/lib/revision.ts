// Revising a goal already submitted in Career Runway. The submitted goal is never changed: the
// revision is the person's own copy, saved here only, and they update Career Runway themselves
// (R53: saved here must never read as filed). DOM-free.

import type { FiledGoal } from '../api/types.ts'
import type { Initiative } from '../data/career-runway.ts'
import { saveBlockReason, sameContent, type GoalDraft } from './goal-form.ts'

export const REVISION_PENDING = 'Revision pending — update it in Career Runway'
export const UNSAVED_REVISION = 'Unsaved revision'
export const NO_CHANGES = "No changes from what's in Career Runway yet. Change something to save a revision."
export const REVISION_SAVED_SR = 'Revision saved here. Update the goal in Career Runway to change it there.'
export const DISCARD_CONFIRM = 'Discard this revision? The goal in Career Runway (mock data) stays as it is.'

export function revisionSavedText(time: string): string {
  return `Revision saved here ${time} · update it in Career Runway to change it there.`
}

/** The submitted goal's fields as a draft, for comparing. */
export function submittedAsDraft(filed: FiledGoal): GoalDraft {
  return {
    id: `rev:${filed.ref}`,
    description: filed.description,
    category: filed.category,
    measure: filed.measure,
    startDate: filed.startDate,
    dueDate: filed.dueDate,
    status: filed.status,
    initiatives: [...filed.initiatives],
    source: 'self',
    savedAt: null,
  }
}

/** Where a revision starts: the saved revision if there is one, else a copy of what was submitted. */
export function revisionFrom(filed: FiledGoal): GoalDraft {
  if (filed.revision) {
    const { revisesRef: _ref, ...rest } = filed.revision
    return { ...rest, id: `rev:${filed.ref}`, initiatives: [...rest.initiatives] }
  }
  return submittedAsDraft(filed)
}

export function isUnchanged(filed: FiledGoal, revision: GoalDraft): boolean {
  return sameContent(revision, submittedAsDraft(filed))
}

/** Why "Save revision" is blocked, or null. The draft rules apply, then "no changes yet". */
export function revisionBlockReason(filed: FiledGoal, revision: GoalDraft): string | null {
  return saveBlockReason(revision) ?? (isUnchanged(filed, revision) ? NO_CHANGES : null)
}

/**
 * The revision as it stands: the unsaved working copy if there is one, else the saved revision,
 * else null (nothing started). Judge "untouched" against this, never the working copy alone: after
 * a reload there is no working copy, but a saved revision is still the person's own text.
 */
export function effectiveRevision(filed: FiledGoal, working: GoalDraft | null): GoalDraft | null {
  return working ?? (filed.revision ? revisionFrom(filed) : null)
}

/** The coach's draft may only land in a revision the person hasn't edited yet. Pass the effective revision. */
export function canApplyToRevision(filed: FiledGoal, revision: GoalDraft | null): boolean {
  return revision === null || isUnchanged(filed, revision)
}

export function revisionApplyHint(filed: FiledGoal, revision: GoalDraft | null, label: string): string {
  return canApplyToRevision(filed, revision)
    ? `Puts it in your revision of ${label}. The submitted goal stays beside it, unchanged. Nothing is saved until you choose Save revision.`
    : "You've already edited this revision. Discard it first to start from the coach's draft, or copy the parts you want."
}

export type WordPart = { kind: 'same' | 'added' | 'removed'; text: string }

/** A word-level compare (whitespace kept with each word). Goals are short, so plain LCS is fine. */
export function diffWords(a: string, b: string): WordPart[] {
  const tok = (s: string) => s.match(/\s*\S+\s*/g) ?? (s ? [s] : [])
  const x = tok(a)
  const y = tok(b)
  const lcs: number[][] = Array.from({ length: x.length + 1 }, () => new Array<number>(y.length + 1).fill(0))
  for (let i = x.length - 1; i >= 0; i--) {
    for (let j = y.length - 1; j >= 0; j--) {
      lcs[i][j] = x[i].trim() === y[j].trim() ? lcs[i + 1][j + 1] + 1 : Math.max(lcs[i + 1][j], lcs[i][j + 1])
    }
  }
  const out: WordPart[] = []
  const push = (kind: WordPart['kind'], text: string) => {
    const last = out[out.length - 1]
    if (last && last.kind === kind) last.text += text
    else out.push({ kind, text })
  }
  let i = 0
  let j = 0
  while (i < x.length && j < y.length) {
    if (x[i].trim() === y[j].trim()) {
      push('same', y[j])
      i++
      j++
    } else if (lcs[i + 1][j] >= lcs[i][j + 1]) {
      push('removed', x[i++])
    } else {
      push('added', y[j++])
    }
  }
  while (i < x.length) push('removed', x[i++])
  while (j < y.length) push('added', y[j++])
  return out
}

export type FieldChange =
  | { field: 'Goal Description' | 'Measure of Success'; kind: 'text'; parts: WordPart[] }
  | { field: 'Category' | 'Start Date' | 'Due Date' | 'Status'; kind: 'value'; from: string; to: string }
  | { field: 'Initiatives'; kind: 'set'; added: Initiative[]; removed: Initiative[] }

/** What the revision changes, in Career Runway's own field names. Changed fields only. */
export function compareGoals(filed: FiledGoal, revision: GoalDraft): FieldChange[] {
  const changes: FieldChange[] = []
  if (filed.description !== revision.description) {
    changes.push({ field: 'Goal Description', kind: 'text', parts: diffWords(filed.description, revision.description) })
  }
  if ((filed.category ?? null) !== (revision.category ?? null)) {
    changes.push({ field: 'Category', kind: 'value', from: filed.category ?? 'No category', to: revision.category ?? 'No category' })
  }
  if (filed.measure !== revision.measure) {
    changes.push({ field: 'Measure of Success', kind: 'text', parts: diffWords(filed.measure, revision.measure) })
  }
  const pairs = [
    ['Start Date', filed.startDate, revision.startDate],
    ['Due Date', filed.dueDate, revision.dueDate],
    ['Status', filed.status, revision.status],
  ] as const
  for (const [field, from, to] of pairs) {
    if (from !== to) changes.push({ field, kind: 'value', from: from || 'None', to: to || 'None' })
  }
  const added = revision.initiatives.filter((i) => !filed.initiatives.includes(i))
  const removed = filed.initiatives.filter((i) => !revision.initiatives.includes(i))
  if (added.length || removed.length) changes.push({ field: 'Initiatives', kind: 'set', added, removed })
  return changes
}
