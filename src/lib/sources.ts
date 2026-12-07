// How the app names where its data came from (the connectors). DOM-free.

import type { ConnectorStatus, UnitGoal } from '../api/types.ts'
import { formatDate } from './format.ts'

/** SuccessFactors documents no Initiatives property on a goal, so a submitted goal has none to show. */
export const NO_SF_INITIATIVES = 'Not provided by SuccessFactors'

/** "Smartsheet · mock · refreshed Nov 12, 2026", with "out of date" when the snapshot is stale. */
export function sourceText(c: ConnectorStatus): string {
  const parts = [c.label]
  if (c.read === 'snapshot') {
    parts.push(c.lastRefreshed ? `refreshed ${formatDate(c.lastRefreshed.slice(0, 10))}` : 'not refreshed yet')
    if (c.stale) parts.push('out of date')
  }
  return parts.join(' · ')
}

/** The chip on grounding read from a snapshot: says "mock" whenever it is. */
export function snapshotChip(source: 'Smartsheet' | 'SharePoint Excel', mock: boolean | undefined): string {
  const tail = source === 'SharePoint Excel' ? ' · source unconfirmed' : ''
  return `${mock === false ? '' : 'Mock '}${source}${tail}`
}

export function unitLabel(g: UnitGoal): string {
  return g.level === 'division' ? `${g.division} division` : (g.team ?? 'Team')
}
