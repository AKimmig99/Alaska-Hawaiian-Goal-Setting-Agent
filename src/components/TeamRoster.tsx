import chevronRightIcon from '@alaskaairux/icons/dist/icons/interface/chevron-right.mjs'
import { Icon } from './Icon'
import type { TeamResponse } from '../api/types.ts'
import { hashFor } from '../lib/routes.ts'

interface Props {
  team: TeamResponse
  selected: string | null
}

/** S6: the team, grouped as the leader's schedule or squads. Sorted by name, never by goals. */
export function TeamRoster({ team, selected }: Props) {
  return (
    <nav className="roster" aria-label="Your team">
      {team.groups.map((g) => {
        const people = team.people.filter((p) => p.groupId === g.id)
        if (people.length === 0) return null
        return (
          <section key={g.id} className="roster-group" aria-labelledby={`group-${g.id}`}>
            <h2 id={`group-${g.id}`} className="roster-group-title">
              {g.label}
              <span className="roster-group-count">
                {' '}
                · {g.people} {g.people === 1 ? 'person' : 'people'}
              </span>
            </h2>
            <ul>
              {people.map((p) => (
                <li key={p.ref}>
                  <a
                    className="roster-row"
                    href={hashFor({ kind: 'team', personRef: p.ref })}
                    aria-current={selected === p.ref ? 'page' : undefined}
                  >
                    <span className="avatar avatar-sm" aria-hidden="true">
                      {p.initials}
                    </span>
                    <span className="roster-text">
                      <span className="roster-name">
                        {p.firstName} {p.lastName}
                        {p.demoPersona && (
                          <span className="chip chip-tint roster-demo" title={`Switch to ${p.firstName} in the header to see their side`}>
                            Demo person
                          </span>
                        )}
                      </span>
                      <span className="roster-meta">
                        {p.roleTitle} ·{' '}
                        {p.submittedGoals === 0
                          ? 'No goals submitted yet'
                          : `${p.submittedGoals} ${p.submittedGoals === 1 ? 'goal' : 'goals'} submitted`}
                      </span>
                    </span>
                    <Icon icon={chevronRightIcon} className="roster-chevron" />
                  </a>
                </li>
              ))}
            </ul>
          </section>
        )
      })}
    </nav>
  )
}
