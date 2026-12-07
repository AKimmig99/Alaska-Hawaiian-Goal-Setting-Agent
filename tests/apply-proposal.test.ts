import { test } from 'node:test'
import assert from 'node:assert/strict'
import type { DraftProposal } from '../src/api/types.ts'
import { MAX_GOALS, applyHint, applyProposal, planApply } from '../src/lib/apply-proposal.ts'
import { emptyGoal, type GoalDraft } from '../src/lib/goal-form.ts'

const proposal: DraftProposal = {
  description: 'Develop a calmer boarding routine.',
  measure: 'By 31 December 2027, guests notice.',
  category: 'Skills Development',
  initiatives: ['Be Best in Class Operators'],
  startDate: '2027-01-01',
  dueDate: '2027-12-31',
  status: 'Not Started',
  sizingNote: null,
  smart: [],
  provenance: [],
  variant: 0,
  variantCount: 2,
  generatedBy: 'scripted_stub',
}

const newId = () => 'new'

test('a truly empty target goal is filled in place', () => {
  const goals = [emptyGoal('a')]
  const r = applyProposal(goals, proposal, 'a', newId)!
  assert.equal(r.id, 'a')
  assert.equal(r.goals.length, 1)
  assert.equal(r.goals[0].description, proposal.description)
  assert.equal(r.goals[0].source, 'coach')
  assert.equal(r.goals[0].savedAt, null, 'applying never saves')
})

test('a goal with only choices made (no text yet) is not overwritten', () => {
  const touched: GoalDraft = {
    ...emptyGoal('a'),
    category: 'Values & Leadership Principles',
    initiatives: ['Invest in our People and Culture'],
    dueDate: '2027-06-30',
    status: 'On Track',
  }
  const r = applyProposal([touched], proposal, 'a', newId)!
  assert.equal(r.id, 'new')
  assert.deepEqual(r.goals[0], touched)
  assert.equal(r.goals[1].description, proposal.description)
  assert.match(applyHint([touched], 'a'), /^Adds it as a new goal; your Goal 1 stays as it is\./)
})

test('the goal limit is respected: no sixth goal, and the hint says why', () => {
  const goals = Array.from({ length: MAX_GOALS }, (_, i) => ({ ...emptyGoal(`g${i}`), description: `Goal ${i}` }))
  assert.deepEqual(planApply(goals, 'g0'), { kind: 'full' })
  assert.equal(applyProposal(goals, proposal, 'g0', newId), null)
  assert.match(applyHint(goals, 'g0'), /Clear or remove a goal first\.$/)
})

test('at the limit, an empty target can still be filled', () => {
  const goals = [...Array.from({ length: MAX_GOALS - 1 }, (_, i) => ({ ...emptyGoal(`g${i}`), description: 'x' })), emptyGoal('e')]
  assert.deepEqual(planApply(goals, 'e'), { kind: 'fill', index: MAX_GOALS - 1 })
  assert.equal(applyHint(goals, 'e'), `Fills Goal ${MAX_GOALS}. Nothing is saved until you choose Save.`)
})

test('without a target, the draft is added as a new goal', () => {
  const r = applyProposal([{ ...emptyGoal('a'), description: 'mine' }], proposal, null, newId)!
  assert.equal(r.goals.length, 2)
  assert.equal(r.goals[0].description, 'mine')
})

import type { FiledGoal } from '../src/api/types.ts'
import { applyFields, fieldsFromPast, startingPointHint, startingPointTarget } from '../src/lib/apply-proposal.ts'

const past: FiledGoal = Object.freeze({
  ref: 'G6-1004',
  planYear: 2026,
  planName: '2026 Delivering Outcomes',
  description: 'Welcome every guest by name.',
  category: 'Values & Leadership Principles',
  measure: 'Guest comments each quarter.',
  startDate: '2026-01-01',
  dueDate: '2026-09-30',
  status: 'Completed',
  initiatives: Object.freeze(['Deliver a Remarkable Travel Experience']) as FiledGoal['initiatives'],
  lastModified: '2026-02-12',
  planId: 6,
  revision: null,
})

test('a past goal starts a draft with this period dates and a fresh status, never changing the past goal', () => {
  const f = fieldsFromPast(past)
  assert.equal(f.startDate, '2027-01-01')
  assert.equal(f.dueDate, '2027-12-31')
  assert.equal(f.status, 'Not Started')
  assert.equal(f.source, 'self')
  f.initiatives.push('Be Best in Class Operators')
  assert.deepEqual(past.initiatives, ['Deliver a Remarkable Travel Experience'])
})

test('a starting point fills only an untouched draft, otherwise adds, and stops at the cap', () => {
  const empty = [emptyGoal('a')]
  assert.equal(startingPointTarget(empty), 'a')
  const r = applyFields(empty, fieldsFromPast(past), startingPointTarget(empty), newId)!
  assert.equal(r.id, 'a')
  assert.match(startingPointHint(empty), /^Copies it into Goal 1, which is empty/)

  const typed = [{ ...emptyGoal('a'), description: 'Mine' }]
  assert.equal(startingPointTarget(typed), null)
  const added = applyFields(typed, fieldsFromPast(past), null, newId)!
  assert.equal(added.goals.length, 2)
  assert.equal(added.goals[0].description, 'Mine')
  assert.match(startingPointHint(typed), /as a new goal, with 2027 dates/)

  const full = Array.from({ length: MAX_GOALS }, (_, i) => ({ ...emptyGoal(`g${i}`), description: 'x' }))
  assert.equal(applyFields(full, fieldsFromPast(past), startingPointTarget(full), newId), null)
  assert.equal(startingPointHint(full), 'You have 5 drafts already. Remove one first.')
})

// -- the proposal's id travels with the goal and comes back on save (audit log: Art 14) ------------

const ID = '0123456789abcdef0123456789abcdef'

test('a proposal\'s draftId goes onto the goal it fills or adds, and applying still never saves', () => {
  const withId = { ...proposal, draftId: ID }
  const filled = applyProposal([emptyGoal('a')], withId, 'a', newId)!
  assert.equal(filled.goals[0].proposalId, ID)
  assert.equal(filled.goals[0].savedAt, null)
  const added = applyProposal([{ ...emptyGoal('a'), description: 'Mine' }], withId, 'a', newId)!
  assert.equal(added.goals[1].proposalId, ID)
  assert.equal(added.goals[0].proposalId, undefined, 'the goal the person wrote has none')
})

test('a proposal without an id (an older server) leaves the goal with none', () => {
  assert.equal(applyProposal([emptyGoal('a')], proposal, 'a', newId)!.goals[0].proposalId, undefined)
})

test('the id survives the person editing the draft', () => {
  const r = applyProposal([emptyGoal('a')], { ...proposal, draftId: ID }, 'a', newId)!
  assert.equal({ ...r.goals[0], description: 'Reworded' }.proposalId, ID)
})
