import { test } from 'node:test'
import assert from 'node:assert/strict'
import type { FiledGoal } from '../src/api/types.ts'
import {
  DISCARD_CONFIRM,
  NO_CHANGES,
  REVISION_PENDING,
  REVISION_SAVED_SR,
  UNSAVED_REVISION,
  canApplyToRevision,
  compareGoals,
  diffWords,
  effectiveRevision,
  revisionApplyHint,
  revisionBlockReason,
  revisionFrom,
  revisionSavedText,
} from '../src/lib/revision.ts'

const filed: FiledGoal = Object.freeze({
  ref: 'G7-1001',
  planYear: 2027,
  planName: '2027 Delivering Outcomes',
  description: 'Give clear, honest updates during delays.',
  category: 'Values & Leadership Principles',
  measure: 'Guest comments reviewed each quarter.',
  startDate: '2027-01-01',
  dueDate: '2027-12-31',
  status: 'Not Started',
  initiatives: Object.freeze(['Deliver a Remarkable Travel Experience']) as FiledGoal['initiatives'],
  lastModified: '2026-10-29',
  planId: 7,
  revision: null,
})

const rebuild = (parts: ReturnType<typeof diffWords>, keep: 'added' | 'removed') =>
  parts.filter((p) => p.kind === 'same' || p.kind === keep).map((p) => p.text).join('')

test('diffWords rebuilds both sides and marks the change', () => {
  const cases: [string, string][] = [
    ['same text', 'same text'],
    ['give clear updates', 'give clear, honest updates'],
    ['a b c d', 'a c d'],
    ['one two three', 'one TWO three'],
    ['', 'new words'],
    ['old words', ''],
  ]
  for (const [a, b] of cases) {
    const parts = diffWords(a, b)
    assert.equal(rebuild(parts, 'added'), b)
    assert.equal(rebuild(parts, 'removed'), a)
  }
  assert.deepEqual(diffWords('same text', 'same text'), [{ kind: 'same', text: 'same text' }])
  const mid = diffWords('one two three', 'one TWO three')
  assert.deepEqual(mid.map((p) => p.kind), ['same', 'removed', 'added', 'same'])
})

test('compareGoals lists only changed fields, in Career Runway names', () => {
  const rev = { ...revisionFrom(filed), status: 'On Track' as const, initiatives: ['Invest in our People and Culture' as const] }
  const changes = compareGoals(filed, rev)
  assert.deepEqual(changes.map((c) => c.field), ['Status', 'Initiatives'])
  assert.deepEqual(changes[0], { field: 'Status', kind: 'value', from: 'Not Started', to: 'On Track' })
  assert.deepEqual(changes[1], {
    field: 'Initiatives',
    kind: 'set',
    added: ['Invest in our People and Culture'],
    removed: ['Deliver a Remarkable Travel Experience'],
  })
  assert.deepEqual(compareGoals(filed, revisionFrom(filed)), [])
})

test('save rules: unchanged is blocked gently, draft rules win first', () => {
  const rev = revisionFrom(filed)
  assert.equal(revisionBlockReason(filed, rev), NO_CHANGES)
  assert.equal(revisionBlockReason(filed, { ...rev, status: 'On Track' }), null)
  assert.match(revisionBlockReason(filed, { ...rev, description: 'x'.repeat(501) })!, /^Shorten the Goal Description by 1 character/)
})

test('revisionFrom starts from a saved revision, else a copy, and never mutates the filed goal', () => {
  const copy = revisionFrom(filed)
  copy.initiatives.push('Be Best in Class Operators')
  assert.deepEqual(filed.initiatives, ['Deliver a Remarkable Travel Experience'])
  const saved = { ...revisionFrom(filed), id: 'uuid', description: 'Edited', savedAt: '2026-11-05T00:00:00.000Z', revisesRef: filed.ref }
  const from = revisionFrom({ ...filed, revision: saved })
  assert.equal(from.description, 'Edited')
  assert.equal(from.savedAt, saved.savedAt)
  assert.ok(!('revisesRef' in from))
})

test('the coach can only fill a revision that has not been edited', () => {
  assert.equal(canApplyToRevision(filed, null), true)
  assert.equal(canApplyToRevision(filed, revisionFrom(filed)), true)
  assert.equal(canApplyToRevision(filed, { ...revisionFrom(filed), measure: 'Changed' }), false)
  assert.match(revisionApplyHint(filed, null, 'submitted goal 1'), /stays beside it, unchanged/)
  assert.match(revisionApplyHint(filed, { ...revisionFrom(filed), measure: 'x' }, 'submitted goal 1'), /already edited/)
})

test('no revision copy claims the change reached Career Runway (R53)', () => {
  const strings = [REVISION_PENDING, UNSAVED_REVISION, NO_CHANGES, REVISION_SAVED_SR, DISCARD_CONFIRM, revisionSavedText('2:14 PM')]
  for (const s of strings) {
    assert.doesNotMatch(s, /filed|synced|sent to|saved (in|to) Career Runway|updated in Career Runway/i, s)
  }
  for (const s of [REVISION_PENDING, NO_CHANGES, REVISION_SAVED_SR, DISCARD_CONFIRM, revisionSavedText('x')]) {
    assert.match(s, /Career Runway/)
  }
})

test('after a reload a saved revision still counts as edited, so the coach cannot overwrite it', () => {
  const saved: FiledGoal = {
    ...filed,
    revision: {
      ...revisionFrom(filed),
      id: 'r1',
      revisesRef: filed.ref,
      measure: 'My own saved wording.',
      savedAt: '2026-11-05T10:00:00Z',
    },
  }
  // No working copy (fresh page load): the effective revision is the saved one.
  const effective = effectiveRevision(saved, null)
  assert.equal(effective?.measure, 'My own saved wording.')
  assert.equal(canApplyToRevision(saved, effective), false)
  assert.match(revisionApplyHint(saved, effective, 'submitted goal 1'), /already edited/)
  // Nothing started at all: the coach may fill it.
  assert.equal(effectiveRevision(filed, null), null)
  assert.equal(canApplyToRevision(filed, effectiveRevision(filed, null)), true)
})

test('initiatives compare as a set: reordering them is not a change', () => {
  const two: FiledGoal = {
    ...filed,
    initiatives: ['Invest in our People and Culture', 'Deliver a Remarkable Travel Experience'],
  }
  const reordered = { ...revisionFrom(two), initiatives: [...two.initiatives].reverse() }
  assert.equal(revisionBlockReason(two, reordered), NO_CHANGES)
  assert.deepEqual(compareGoals(two, reordered), [])
  assert.equal(canApplyToRevision(two, reordered), true)
})
