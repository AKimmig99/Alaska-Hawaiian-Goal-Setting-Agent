import { api } from '../api/client.ts'
import type { Persona } from '../api/types.ts'
import { useApiResource } from '../hooks/useApiResource.ts'
import { roleContextRows } from '../lib/role-card.ts'

export function RoleContextCard({ persona }: { persona: Persona }) {
  // Read as this person from SuccessFactors; until it arrives (or if it fails) the card shows the HR profile alone.
  const { state } = useApiResource(`${persona.id}:/role-context`, () => api.roleContext(persona.id))
  const rows = state.status === 'ready' ? roleContextRows(state.data) : []
  return (
    <section className="role-card" aria-labelledby="role-card-name">
      <span className="avatar avatar-lg" aria-hidden="true">{persona.initials}</span>
      <div className="role-main">
        <h2 id="role-card-name" className="role-name">
          {persona.firstName} {persona.lastName}
        </h2>
        <p className="role-title">{persona.roleTitle}</p>
        <dl className="role-facts">
          <div>
            <dt>Career</dt>
            <dd>
              Career step {persona.careerStep} · {persona.careerStageLabel}
            </dd>
          </div>
          <div>
            <dt>Where</dt>
            <dd>
              {persona.division} · {persona.team} · {persona.base}
            </dd>
          </div>
          {rows.map((r) => (
            <div key={r.label}>
              <dt>{r.label}</dt>
              <dd>{r.value}</dd>
            </div>
          ))}
          <div>
            <dt>Manager</dt>
            <dd>
              {persona.manager.firstName} {persona.manager.lastName}, {persona.manager.title}
            </dd>
          </div>
        </dl>
        <p className="role-foot">
          From your HR profile. Suggestions are sized to your career stage.
          {persona.illustrativeNote && <span className="role-note"> {persona.illustrativeNote}</span>}
        </p>
      </div>
    </section>
  )
}
