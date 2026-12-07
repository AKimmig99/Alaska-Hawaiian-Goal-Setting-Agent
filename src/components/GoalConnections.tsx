import { api } from '../api/client.ts'
import type { Persona } from '../api/types.ts'
import { useApiResource } from '../hooks/useApiResource.ts'
import { formatDate } from '../lib/format.ts'
import { snapshotChip, unitLabel } from '../lib/sources.ts'

/**
 * What the person's goals can connect to: the enterprise plan's L1 initiatives in their division
 * (Smartsheet) and their division's and team's goals (SharePoint Excel). Context only: nothing here
 * changes a goal, and both sources are mock until Alaska confirms them.
 */
export function GoalConnections({ persona }: { persona: Persona }) {
  const { state, retry } = useApiResource(`${persona.id}:/grounding`, () => api.grounding(persona.id))

  return (
    <section className="panel connections" aria-labelledby="connections-title">
      <h2 id="connections-title" className="panel-title">
        Where your goals connect
      </h2>
      {state.status === 'loading' && (
        <p className="panel-empty" role="status">
          Loading the plan…
        </p>
      )}
      {state.status === 'error' && (
        <div role="alert">
          <p className="panel-empty">Couldn't load the enterprise and team goals. Your goals are unaffected.</p>
          <button type="button" className="text-button" onClick={retry}>
            Try again
          </button>
        </div>
      )}
      {state.status === 'ready' && <Connections data={state.data} />}
    </section>
  )
}

function Connections({ data }: { data: Awaited<ReturnType<typeof api.grounding>> }) {
  const { enterprise, teamGoals } = data
  const initiatives = enterprise.outcomes.flatMap((o) => o.initiatives.map((i) => ({ ...i, outcome: o.title })))
  return (
    <>
      <p className="connections-lede">For context. Nothing here changes your goals.</p>

      <h3 className="connections-head">
        Enterprise plan{enterprise.planYear ? ` ${enterprise.planYear}` : ''} · {data.division}
        <span className="chip chip-mock">{snapshotChip('Smartsheet', enterprise.mock)}</span>
      </h3>
      {!enterprise.available ? (
        <p className="panel-empty">The enterprise plan hasn't been read yet.</p>
      ) : initiatives.length === 0 ? (
        <p className="panel-empty">No initiatives for {data.division} in the plan.</p>
      ) : (
        <ul className="connections-list">
          {initiatives.map((i) => (
            <li key={i.ref}>
              <span className="connections-title">{i.title}</span>
              <span className="connections-meta">
                Under “{i.outcome}”{i.statusLabel ? ` · ${i.statusLabel}` : ''}
              </span>
            </li>
          ))}
        </ul>
      )}
      {enterprise.rejectedRows > 0 && (
        <p className="connections-note">
          {enterprise.rejectedRows === 1 ? '1 row' : `${enterprise.rejectedRows} rows`} in the plan couldn't be read and{' '}
          {enterprise.rejectedRows === 1 ? "isn't" : "aren't"} shown.
        </p>
      )}

      <h3 className="connections-head">
        Your division and team
        <span className="chip chip-mock">{snapshotChip('SharePoint Excel', teamGoals.mock)}</span>
      </h3>
      {!teamGoals.available ? (
        <p className="panel-empty">Division and team goals haven't been read yet.</p>
      ) : teamGoals.goals.length === 0 ? (
        <p className="panel-empty">No goals for your division or team in the workbook.</p>
      ) : (
        <ul className="connections-list">
          {teamGoals.goals.map((g) => (
            <li key={`${g.level}:${g.title}`}>
              <span className="connections-title">{g.title}</span>
              <span className="connections-meta">
                {unitLabel(g)}
                {g.lastReviewed ? ` · reviewed ${formatDate(g.lastReviewed)}` : ''}
              </span>
            </li>
          ))}
        </ul>
      )}
    </>
  )
}
