import { test } from 'node:test'
import assert from 'node:assert/strict'
import { hashFor, parseHash, viewTitle, type View } from '../src/lib/routes.ts'

test('leaders reach all three views and each round-trips through its hash', () => {
  const views: View[] = [
    { kind: 'goals' },
    { kind: 'team', personRef: null },
    { kind: 'team', personRef: 'mateo-ferreira' },
    { kind: 'insights' },
  ]
  for (const v of views) assert.deepEqual(parseHash(hashFor(v), true), v)
  assert.equal(hashFor({ kind: 'team', personRef: 'noor' }), '#/team/noor')
})

test('an individual contributor always lands on My goals', () => {
  for (const h of ['#/team', '#/team/noor', '#/insights']) assert.deepEqual(parseHash(h, false), { kind: 'goals' })
})

test('empty, unknown and malformed hashes fall back safely', () => {
  for (const h of ['', '#', '#/', '#/nope', '#/insights/extra']) assert.deepEqual(parseHash(h, true), { kind: 'goals' })
  assert.deepEqual(parseHash('#/team/bad%20ref!', true), { kind: 'team', personRef: null })
})

test('each view has its own document title', () => {
  const titles = new Set((['goals', 'insights', 'admin'] as const).map((kind) => viewTitle({ kind })))
  titles.add(viewTitle({ kind: 'team', personRef: null }))
  assert.equal(titles.size, 4)
})

test('only an admin reaches the admin view, and it round-trips through its hash', () => {
  assert.equal(hashFor({ kind: 'admin' }), '#/admin')
  assert.deepEqual(parseHash('#/admin', false, true), { kind: 'admin' })
  assert.deepEqual(parseHash('#/admin', true, true), { kind: 'admin' })
  // Not an admin (the default too): quietly My goals, whether or not they lead a team.
  for (const team of [true, false]) {
    assert.deepEqual(parseHash('#/admin', team), { kind: 'goals' })
    assert.deepEqual(parseHash('#/admin', team, false), { kind: 'goals' })
  }
  assert.deepEqual(parseHash('#/admin/extra', true, true), { kind: 'goals' })
})

test('an admin who leads no team still never reaches the team views', () => {
  for (const h of ['#/team', '#/team/noor', '#/insights']) assert.deepEqual(parseHash(h, false, true), { kind: 'goals' })
})

test('a broken escape in a team hash goes to the roster instead of throwing', () => {
  assert.deepEqual(parseHash('#/team/%E0%A4%A', true), { kind: 'team', personRef: null })
  assert.deepEqual(parseHash('#/team/%', true), { kind: 'team', personRef: null })
  assert.deepEqual(parseHash('#/team/%E0%A4%A', false), { kind: 'goals' })
})
