import type { RoleContextCard } from '../api/types.ts'

export const NO_ROLE_DESCRIPTION = 'No role description found'

export interface RoleCardRow {
  label: string
  value: string
}

/** The role card's two rows from GET /api/role-context: "Your role" and "Role description". */
export function roleContextRows(rc: RoleContextCard): RoleCardRow[] {
  const from = rc.titleSource === 'successfactors' ? ' (from SuccessFactors)' : ''
  const description = rc.roleDescription ? `${rc.roleDescription.title}, ${rc.roleDescription.date}` : NO_ROLE_DESCRIPTION
  return [
    { label: 'Your role', value: `${rc.title}${from}` },
    { label: 'Role description', value: description },
  ]
}
