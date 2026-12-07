import { test } from 'node:test'
import assert from 'node:assert/strict'
import {
  dateBlockReason,
  checkLimit,
  emptyGoal,
  missingForCareerRunway,
  saveBlockReason,
} from '../src/lib/goal-form.ts'

test('emptyGoal uses the plan-year defaults and leaves Category unselected', () => {
  const g = emptyGoal('g1')
  assert.equal(g.startDate, '2027-01-01')
  assert.equal(g.dueDate, '2027-12-31')
  assert.equal(g.status, 'Not Started')
  assert.equal(g.category, null)
  assert.deepEqual(g.initiatives, [])
  assert.equal(g.savedAt, null)
})

test('checkLimit boundaries for the 500-character description', () => {
  assert.equal(checkLimit('x'.repeat(449), 'description').state, 'ok')
  assert.equal(checkLimit('x'.repeat(450), 'description').state, 'near')
  assert.equal(checkLimit('x'.repeat(500), 'description').state, 'near')
  const over = checkLimit('x'.repeat(501), 'description')
  assert.equal(over.state, 'over')
  assert.equal(over.remaining, -1)
  assert.equal(over.max, 500)
})

test('checkLimit boundaries for the 1000-character measure', () => {
  assert.equal(checkLimit('x'.repeat(899), 'measure').state, 'ok')
  assert.equal(checkLimit('x'.repeat(900), 'measure').state, 'near')
  assert.equal(checkLimit('x'.repeat(1000), 'measure').state, 'near')
  assert.equal(checkLimit('x'.repeat(1001), 'measure').state, 'over')
})

test('Save needs a description, not a measure, and is blocked over the limit with a reason', () => {
  const g = emptyGoal('g1')
  assert.equal(saveBlockReason(g), 'Add a Goal Description to save this draft.')
  assert.equal(saveBlockReason({ ...g, description: 'Develop something useful.' }), null)
  const long = { ...g, description: 'x'.repeat(523) }
  assert.equal(saveBlockReason(long), 'Shorten the Goal Description by 23 characters. Career Runway accepts up to 500.')
  const longMeasure = { ...g, description: 'ok', measure: 'y'.repeat(1001) }
  assert.match(saveBlockReason(longMeasure) ?? '', /Measure of Success by 1 character\. .*1000/)
})

test('missingForCareerRunway lists empty required fields', () => {
  const g = { ...emptyGoal('g1'), description: 'Develop x' }
  assert.deepEqual(missingForCareerRunway(g), ['Measure of Success'])
  assert.deepEqual(missingForCareerRunway({ ...g, dueDate: '' }), ['Measure of Success', 'Due Date'])
})

test('dates: start on or before due, near the plan year, same reasons as the server', () => {
  assert.equal(dateBlockReason('2027-01-01', '2027-12-31'), null)
  assert.equal(dateBlockReason('', ''), null)
  assert.equal(dateBlockReason('2027-06-01', '2027-06-01'), null)
  assert.equal(dateBlockReason('2027-07-01', '2027-06-30'), 'Start Date must be on or before Due Date.')
  assert.equal(dateBlockReason('1900-01-01', ''), 'Start Date must fall between 2026 and 2029.')
  assert.equal(dateBlockReason('', '9999-12-31'), 'Due Date must fall between 2026 and 2029.')
  assert.equal(dateBlockReason('20270101', ''), 'Start Date must be a date (YYYY-MM-DD).')
  assert.equal(dateBlockReason('2027-02-30', ''), 'Start Date must be a date (YYYY-MM-DD).')
  // Year range is checked before the calendar, on both sides, so year 0 reads the same everywhere.
  assert.equal(dateBlockReason('0000-01-01', ''), 'Start Date must fall between 2026 and 2029.')
  assert.equal(dateBlockReason('0000-02-30', ''), 'Start Date must fall between 2026 and 2029.')
  const g = { ...emptyGoal('g1'), description: 'Develop x', startDate: '2027-12-31', dueDate: '2027-01-01' }
  assert.equal(saveBlockReason(g), 'Start Date must be on or before Due Date.')
})
