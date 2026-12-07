import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { CATEGORIES, FIELD_LIMITS, INITIATIVES, STATUSES } from '../src/data/career-runway.ts'

// The backend reads fixtures/*.json directly; the UI mirrors only the picklists and limits.
function load(name: string): Record<string, unknown> {
  return JSON.parse(readFileSync(new URL(`../fixtures/${name}`, import.meta.url), 'utf8'))
}

test('Career Runway picklists match the template verbatim', () => {
  const t = load('career-runway-template.json') as {
    categories: unknown; statuses: unknown; initiatives: unknown
    fields: { name: string; maxLength?: number }[]
  }
  assert.deepEqual(CATEGORIES, t.categories)
  assert.deepEqual(STATUSES, t.statuses)
  assert.deepEqual(INITIATIVES, t.initiatives)
  assert.equal(CATEGORIES.length, 3)
  assert.equal(INITIATIVES.length, 4)
  const limit = (n: string) => t.fields.find((f) => f.name === n)?.maxLength
  assert.equal(FIELD_LIMITS.description, limit('Goal Description'))
  assert.equal(FIELD_LIMITS.measure, limit('Measure of Success'))
  assert.equal(FIELD_LIMITS.description, 500)
  assert.equal(FIELD_LIMITS.measure, 1000)
})
