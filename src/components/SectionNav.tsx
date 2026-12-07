import type { View } from '../lib/routes.ts'

interface Props {
  current: View['kind']
  /** A people leader: Team goals and Team insights. */
  team: boolean
  /** An admin: the goal coach controls. The server enforces this too; the link is only a convenience. */
  admin?: boolean
}

const LINKS = [
  { kind: 'goals', href: '#/goals', label: 'My goals', short: 'My goals', team: false, admin: false },
  { kind: 'team', href: '#/team', label: 'Team goals', short: 'Team', team: true, admin: false },
  { kind: 'insights', href: '#/insights', label: 'Team insights', short: 'Insights', team: true, admin: false },
  { kind: 'admin', href: '#/admin', label: 'Admin', short: 'Admin', team: false, admin: true },
] as const

/**
 * The views this person can see (My goals; Team goals and Team insights for a people leader; Admin
 * for an admin): links, not ARIA tabs, because each view is a page with its own URL (reload keeps it, Back works). At narrow widths the labels shorten visually only; the
 * accessible name stays the full label.
 */
export function SectionNav({ current, team, admin = false }: Props) {
  const links = LINKS.filter((l) => (!l.team || team) && (!l.admin || admin))
  return (
    <nav className="section-nav" aria-label="Sections">
      <ul>
        {links.map((l) => (
          <li key={l.kind}>
            <a href={l.href} aria-current={current === l.kind ? 'page' : undefined}>
              <span className="nav-full">{l.label}</span>
              <span className="nav-short" aria-hidden="true">
                {l.short}
              </span>
            </a>
          </li>
        ))}
      </ul>
    </nav>
  )
}
