import { test } from 'node:test'
import assert from 'node:assert/strict'
import type { RoleContextCard } from '../src/api/types.ts'
import { NO_ROLE_DESCRIPTION, roleContextRows } from '../src/lib/role-card.ts'

const matched: RoleContextCard = {
  title: 'Data Engineer',
  titleSource: 'successfactors',
  roleDescription: { title: 'Data Engineer', date: '2026-11-18' },
  match: 'matched',
  via: 'exact',
}

test('a matched role shows the SuccessFactors title and the role description with its date', () => {
  assert.deepEqual(roleContextRows(matched), [
    { label: 'Your role', value: 'Data Engineer (from SuccessFactors)' },
    { label: 'Role description', value: 'Data Engineer, 2026-11-18' },
  ])
})

test('an alias match shows the description title, not the person title', () => {
  const rows = roleContextRows({ ...matched, title: 'Cargo Account Manager', roleDescription: { title: 'Sales Account Manager', date: '2026-11-18' }, via: 'alias' })
  assert.equal(rows[0].value, 'Cargo Account Manager (from SuccessFactors)')
  assert.equal(rows[1].value, 'Sales Account Manager, 2026-11-18')
})

test('an unmatched role says no role description was found', () => {
  const rows = roleContextRows({ ...matched, roleDescription: null, match: 'unmatched', via: null })
  assert.equal(rows[1].value, NO_ROLE_DESCRIPTION)
})

test('without SuccessFactors the title is not credited to it', () => {
  assert.equal(roleContextRows({ ...matched, titleSource: 'profile', roleDescription: null, match: 'unmatched', via: null })[0].value, 'Data Engineer')
})
