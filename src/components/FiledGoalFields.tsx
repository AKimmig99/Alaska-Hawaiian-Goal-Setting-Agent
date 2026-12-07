import type { FiledGoal } from '../api/types.ts'
import { formatDate } from '../lib/format.ts'
import { NO_SF_INITIATIVES } from '../lib/sources.ts'

/** A submitted goal's fields, read-only, in Career Runway's order. */
export function FiledGoalFields({ goal }: { goal: FiledGoal }) {
  return (
    <dl className="filed-fields">
      <div>
        <dt>Goal Description</dt>
        <dd className="filed-text">{goal.description}</dd>
      </div>
      <div>
        <dt>Category</dt>
        <dd>{goal.category ?? 'No category'}</dd>
      </div>
      <div>
        <dt>Measure of Success</dt>
        <dd>{goal.measure || 'None'}</dd>
      </div>
      <div className="filed-pair">
        <dt>Start Date</dt>
        <dd>{goal.startDate ? formatDate(goal.startDate) : 'None'}</dd>
      </div>
      <div className="filed-pair">
        <dt>Due Date</dt>
        <dd>{goal.dueDate ? formatDate(goal.dueDate) : 'None'}</dd>
      </div>
      <div className="filed-pair">
        <dt>Status</dt>
        <dd>{goal.status}</dd>
      </div>
      <div>
        <dt>Initiatives</dt>
        <dd>
          {goal.initiatives.length ? (
            <span className="chip-row">
              {goal.initiatives.map((i) => (
                <span key={i} className="chip">
                  {i}
                </span>
              ))}
            </span>
          ) : (
            NO_SF_INITIATIVES
          )}
        </dd>
      </div>
    </dl>
  )
}
