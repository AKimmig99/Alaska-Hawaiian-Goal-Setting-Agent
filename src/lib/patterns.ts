// Goals the person has come back to across periods: card copy and the browser-only "these
// aren't the same goal" list. DOM-free. The matching itself is on the server
// (backend/app/patterns/recurring.py).

import type { GoalPattern } from '../api/types.ts'

const REF = /^[A-Za-z0-9-]{1,64}$/
const MAX_DISMISSED = 50

export const PATTERNS_HEADING = "Goals you've come back to"
export const PATTERNS_LEDE =
  "Some of your goals look alike from one period to the next. Coming back to a goal often means it matters to you, so it can help to look at how it's gone."
export const PATTERNS_PRIVACY =
  "Only you can see this. It isn't shown to your manager or in team views. Mock data · scripted, no AI model."
export const STRONG_NOTE =
  "When a goal stays in your plans this long, it can help to look at what's helped and what's got in the way. There's no right answer."
export const TALK_HINT = 'A short scripted conversation. Nothing changes unless you choose it.'
export const DISMISSED_STATUS = "Hidden on this browser. These goals won't be grouped again."
export const PATTERNS_EMPTY = 'No goals look alike across your periods. If one shows up in more than one period, it will appear here.'
export const PATTERNS_ERROR = "Couldn't look for patterns right now. Your goals are unaffected."
export const REFLECT_TITLE = 'Looking back on a goal'

/** A stable key for a pattern: its goal refs, in any order. */
export function threadKey(t: Pick<GoalPattern, 'goals'>): string {
  return t.goals
    .map((g) => g.ref)
    .sort()
    .join('|')
}

/** Reads the stored dismissals defensively: refs-only keys, at most 50, anything else dropped. */
export function parseDismissed(raw: unknown): string[] {
  if (!Array.isArray(raw)) return []
  const ok = raw.filter((k): k is string => typeof k === 'string' && k.length > 0 && k.split('|').every((r) => REF.test(r)))
  return [...new Set(ok)].slice(0, MAX_DISMISSED)
}

export function visibleThreads<T extends Pick<GoalPattern, 'goals'>>(threads: T[], dismissed: readonly string[]): T[] {
  const hidden = new Set(dismissed)
  return threads.filter((t) => !hidden.has(threadKey(t)))
}

/** "a, b and c" */
function joinWords(words: readonly string[]): string {
  return words.length <= 1 ? (words[0] ?? '') : `${words.slice(0, -1).join(', ')} and ${words[words.length - 1]}`
}

/** "2024, 2025, 2026 and 2027" */
export function periodsPhrase(years: readonly number[]): string {
  return joinWords(years.map(String))
}

/** The years a goal came back in, listed plainly: no count, no "running", nothing streak-like. */
export function patternEyebrow(t: Pick<GoalPattern, 'planYears'>): string {
  return `In your goals in ${periodsPhrase(t.planYears)}`
}

/** The words behind the match, honestly: "Looks similar because they share the words ..." */
export function whyLine(t: Pick<GoalPattern, 'sharedWords'>): string {
  const words = t.sharedWords
  if (words.length === 0) return 'Matched on wording only, so it can be wrong.'
  return `Looks similar because they share the words ${joinWords(words)}. Matched on wording only, so it can be wrong.`
}

/** "Become a steady point..." as a heading, or a neutral fallback. */
export function patternHeading(t: Pick<GoalPattern, 'topic'>): string {
  if (!t.topic) return "A goal you've come back to"
  return t.topic[0].toUpperCase() + t.topic.slice(1)
}

/** Where a next step from "Talk it through" goes: a revision of the submitted goal, or a new draft. */
export function reflectionTarget(t: Pick<GoalPattern, 'currentRef'>): { kind: 'revision'; ref: string } | { kind: 'draft' } {
  return t.currentRef ? { kind: 'revision', ref: t.currentRef } : { kind: 'draft' }
}

export function hiddenCountText(n: number): string {
  return `You've hidden ${n} ${n === 1 ? 'pattern' : 'patterns'}.`
}

/** Splits a description into plain and shared-word parts for highlighting. */
export function highlightParts(text: string, spans: readonly (readonly [number, number])[]): { text: string; shared: boolean }[] {
  const out: { text: string; shared: boolean }[] = []
  let at = 0
  for (const [start, end] of [...spans].sort((a, b) => a[0] - b[0])) {
    if (start < at || end > text.length || start >= end) continue
    if (start > at) out.push({ text: text.slice(at, start), shared: false })
    out.push({ text: text.slice(start, end), shared: true })
    at = end
  }
  if (at < text.length) out.push({ text: text.slice(at), shared: false })
  return out
}
