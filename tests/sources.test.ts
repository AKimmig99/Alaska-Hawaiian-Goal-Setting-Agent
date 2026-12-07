import { test } from 'node:test'
import assert from 'node:assert/strict'
import type { ConnectorStatus } from '../src/api/types.ts'
import { NO_SF_INITIATIVES, snapshotChip, sourceText, unitLabel } from '../src/lib/sources.ts'

const base: ConnectorStatus = {
  id: 'smartsheet',
  source: 'Smartsheet',
  what: 'enterprise goals',
  mode: 'mock',
  label: 'Smartsheet · mock',
  lastRefreshed: '2026-11-12T14:51:17Z',
  sourceModified: '2026-11-02T22:41:09Z',
  stale: false,
  read: 'snapshot',
}

test('a snapshot source says its mode and when it was refreshed', () => {
  assert.equal(sourceText(base), 'Smartsheet · mock · refreshed Nov 12, 2026')
  assert.equal(sourceText({ ...base, stale: true }), 'Smartsheet · mock · refreshed Nov 12, 2026 · out of date')
  assert.equal(sourceText({ ...base, lastRefreshed: null }), 'Smartsheet · mock · not refreshed yet')
})

test('a per-request source is just its label', () => {
  assert.equal(sourceText({ ...base, id: 'successfactors', label: 'SuccessFactors · mock', read: 'per request', lastRefreshed: null }), 'SuccessFactors · mock')
})

test('snapshot chips say mock unless the snapshot says it is live', () => {
  assert.equal(snapshotChip('Smartsheet', true), 'Mock Smartsheet')
  assert.equal(snapshotChip('Smartsheet', undefined), 'Mock Smartsheet')
  assert.equal(snapshotChip('Smartsheet', false), 'Smartsheet')
  assert.equal(snapshotChip('SharePoint Excel', true), 'Mock SharePoint Excel · source unconfirmed')
})

test('unit goals are labelled by division or team, never by a person', () => {
  const g = { level: 'division', division: 'Commercial', team: null, title: 't', description: null, initiative: null, enterpriseOutcome: null, lastReviewed: null, sourceUrl: null } as const
  assert.equal(unitLabel(g), 'Commercial division')
  assert.equal(unitLabel({ ...g, level: 'team', team: 'Data Platform' }), 'Data Platform')
  assert.match(NO_SF_INITIATIVES, /SuccessFactors/)
})
