import { api } from '../api/client.ts'
import type { Persona, UnitGoals } from '../api/types.ts'
import { planName } from '../data/career-runway.ts'
import { useApiResource } from '../hooks/useApiResource.ts'
import { formatDate } from '../lib/format.ts'
import { snapshotChip, unitLabel } from '../lib/sources.ts'
import { FocusSummary } from './FocusSummary.tsx'
import { SkillHeatmap } from './SkillHeatmap.tsx'
import { SupportDisclosure } from './SupportDisclosure.tsx'

/** FR28, shown as a concept preview: what the team wants to build, from submitted goals only. */
export function TeamInsightsPage({ leader }: { leader: Persona }) {
  const { state, retry } = useApiResource(`${leader.id}:/team/insights`, () => api.teamInsights(leader.id))

  return (
    <>
      <div className="page-head">
        <p className="eyebrow">{planName()} · Team insights</p>
        <h1 className="page-title" tabIndex={-1}>
          What your team wants to build
        </h1>
        <p className="page-sub">
          Skill themes across the goals your team has submitted, to show where upskilling could help most.
        </p>
        <p className="chip-row">
          <span className="chip chip-mock">Mock Career Runway data</span>
          <span className="chip chip-mock">Concept preview · not in pilot scope</span>
        </p>
      </div>

      <SupportDisclosure>
        <p>
          Numbers from fewer than 5 people are hidden, along with any that could otherwise be worked out from the rest of the row. A group where everyone or no one has a theme still shows 100% or 0%.
        </p>
      </SupportDisclosure>

      {state.status === 'loading' && (
        <p className="status-line" role="status">
          Loading team insights…
        </p>
      )}
      {state.status === 'error' && (
        <div className="status-panel" role="alert">
          <h2 className="section-title">Couldn't load team insights</h2>
          <p>{state.message}</p>
          <button type="button" className="btn btn-secondary" onClick={retry}>
            Try again
          </button>
        </div>
      )}
      {state.status === 'ready' &&
        (state.data.tooSmall ? (
          <p className="filed-empty insights-small">
            Your team is too small to show insights. They appear once at least {state.data.minPeople} people have submitted
            goals.
          </p>
        ) : (
          <div className="insights">
            <FocusSummary focus={state.data.focus} />
            <section aria-labelledby="heatmap-title" className="heatmap-section">
              <h2 id="heatmap-title" className="section-title">
                Skill themes by group
              </h2>
              <SkillHeatmap insights={state.data} />
            </section>
            <details className="theme-notes">
              <summary>About these themes</summary>
              <dl>
                {state.data.rows.map((r) => (
                  <div key={r.theme.id}>
                    <dt>{r.theme.label}</dt>
                    <dd>{r.theme.description}</dd>
                  </div>
                ))}
              </dl>
              <p>
                Themes are illustrative tags on mock goals; Career Runway doesn't record them. How goals would be tagged for
                real is an open question.
              </p>
            </details>
          </div>
        ))}
      {state.status === 'ready' && <UnitGoalsSection goals={state.data.teamGoals} />}
    </>
  )
}

/** The leader's division and team goals from the team-goals workbook. Unit-level, never per person. */
function UnitGoalsSection({ goals }: { goals: UnitGoals }) {
  return (
    <section aria-labelledby="unit-goals-title" className="unit-goals">
      <h2 id="unit-goals-title" className="section-title">
        Team and division goals <span className="chip chip-mock">{snapshotChip('SharePoint Excel', goals.mock)}</span>
      </h2>
      {!goals.available ? (
        <p className="filed-empty">The team goals workbook hasn't been read yet.</p>
      ) : goals.goals.length === 0 ? (
        <p className="filed-empty">No goals for your division or team in the workbook.</p>
      ) : (
        <>
          <p className="list-lede">
            What your division and team set out to do{goals.planYear ? ` in ${goals.planYear}` : ''}, for reading alongside your team's skill themes.
            {goals.sourceModified ? ` Workbook last changed ${formatDate(goals.sourceModified.slice(0, 10))}.` : ''}
          </p>
          <ul className="unit-goal-list">
            {goals.goals.map((g) => (
              <li key={`${g.level}:${g.title}`} className="unit-goal">
                <p className="eyebrow">{unitLabel(g)}</p>
                <p className="summary-text">{g.title}</p>
                {g.description && <p className="unit-goal-desc">{g.description}</p>}
                {g.initiative && (
                  <p className="chip-row">
                    <span className="chip chip-quiet">{g.initiative}</span>
                  </p>
                )}
              </li>
            ))}
          </ul>
        </>
      )}
    </section>
  )
}
