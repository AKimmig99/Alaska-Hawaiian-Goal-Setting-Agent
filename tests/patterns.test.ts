import { test } from 'node:test'
import assert from 'node:assert/strict'
import {
  DISMISSED_STATUS,
  PATTERNS_EMPTY,
  PATTERNS_ERROR,
  PATTERNS_HEADING,
  PATTERNS_LEDE,
  PATTERNS_PRIVACY,
  STRONG_NOTE,
  TALK_HINT,
  highlightParts,
  parseDismissed,
  patternEyebrow,
  patternHeading,
  periodsPhrase,
  reflectionTarget,
  threadKey,
  visibleThreads,
  whyLine,
} from '../src/lib/patterns.ts'

const goals = (...refs: string[]) => refs.map((ref) => ({ ref }))

test('a pattern key does not depend on goal order', () => {
  assert.equal(threadKey({ goals: goals('B-2', 'A-1') } as never), threadKey({ goals: goals('A-1', 'B-2') } as never))
})

test('stored dismissals are refs only, de-duplicated and capped', () => {
  assert.deepEqual(parseDismissed('nope'), [])
  assert.deepEqual(parseDismissed([1, null, 'A-1|B-2', 'A-1|B-2', 'free text here', 'x'.repeat(65)]), ['A-1|B-2'])
  assert.equal(parseDismissed(Array.from({ length: 80 }, (_, i) => `R-${i}`)).length, 50)
})

test('hidden patterns are filtered out', () => {
  const ts = [{ goals: goals('A', 'B') }, { goals: goals('C', 'D') }]
  assert.deepEqual(visibleThreads(ts as never[], ['B|A'.split('|').sort().join('|')]), [ts[1]])
})

test('copy for periods, strength and the match', () => {
  assert.equal(periodsPhrase([2024, 2025, 2026, 2027]), '2024, 2025, 2026 and 2027')
  assert.equal(periodsPhrase([2025, 2027]), '2025 and 2027')
  assert.equal(patternEyebrow({ planYears: [2024, 2025, 2026, 2027] }), 'In your goals in 2024, 2025, 2026 and 2027')
  assert.equal(patternEyebrow({ planYears: [2025, 2027] }), 'In your goals in 2025 and 2027')
  // Listed plainly, never as a count or a streak.
  assert.doesNotMatch(patternEyebrow({ planYears: [2022, 2024, 2025, 2026, 2027] }), /running|periods|\d+ (times|years)/)
  assert.match(whyLine({ sharedWords: ['Python', 'Spark'] }), /share the words Python and Spark\. Matched on wording only, so it can be wrong\./)
  assert.equal(patternHeading({ topic: 'keep going' }), 'Keep going')
  assert.equal(patternHeading({ topic: null }), "A goal you've come back to")
})

test('a next step revises the submitted goal when there is one, otherwise it is a new draft', () => {
  assert.deepEqual(reflectionTarget({ currentRef: 'CR-1' }), { kind: 'revision', ref: 'CR-1' })
  assert.deepEqual(reflectionTarget({ currentRef: null }), { kind: 'draft' })
})

test('highlighting splits text at the shared words and ignores bad spans', () => {
  assert.deepEqual(highlightParts('Stay calm and clear', [[5, 9], [14, 19], [6, 8], [18, 40]]), [
    { text: 'Stay ', shared: false },
    { text: 'calm', shared: true },
    { text: ' and ', shared: false },
    { text: 'clear', shared: true },
  ])
})

test('the card copy is supportive, private and never reads as filed', () => {
  const copy = [PATTERNS_HEADING, PATTERNS_LEDE, PATTERNS_PRIVACY, STRONG_NOTE, TALK_HINT, DISMISSED_STATUS, PATTERNS_EMPTY, PATTERNS_ERROR].join(' ')
  assert.doesNotMatch(copy, /\bfail|streak|score|behind|should have|filed|synced|again and again/i)
  assert.match(PATTERNS_PRIVACY, /Only you can see this/)
})
