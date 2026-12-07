import type { ReactNode } from 'react'
import { CATEGORIES, ENTRY_DEADLINE } from '../data/career-runway.ts'
import type { CareerRunwayApi } from '../hooks/useCareerRunway.ts'
import type { GoalDraft } from '../lib/goal-form.ts'

interface Props {
  /** Shown above the set (Where your goals connect). */
  lead?: ReactNode
  saved: readonly GoalDraft[]
  filed: Pick<CareerRunwayApi, 'status' | 'current' | 'submittedCount'>
}

/**
 * S4: an advisory look at the set. Never a score, a gate or red styling. Only submitted goals
 * count toward Career Runway's three (CON3); drafts and revisions count for nothing there.
 */
export function SetReview({ lead, saved, filed }: Props) {
  // Coverage reads across submitted goals (as submitted) and saved drafts.
  const submitted = filed.status === 'ready' ? (filed.current?.goals ?? []) : []
  const set: { category: string | null }[] = [...submitted, ...saved]
  const counts = CATEGORIES.map((c) => ({ label: c.value, count: set.filter((g) => g.category === c.value).length }))
  const uncategorized = set.filter((g) => g.category === null).length
  const n = filed.submittedCount

  const advice: string[] = []
  if (set.length > 0) {
    const used = counts.filter((c) => c.count > 0)
    if (used.length === 1 && uncategorized === 0 && set.length > 1) {
      advice.push(`All your goals sit under ${used[0].label}. Worth a look at balance; your call.`)
    }
    if (counts.find((c) => c.label === 'Skills Development')?.count === 0) {
      advice.push(
        "Nothing under Skills Development yet. That's optional, though many people include one goal that builds their effectiveness in role.",
      )
    }
    if (filed.status === 'ready' && n < 3) {
      advice.push(`Career Runway asks for three goals. You have ${n} there (mock data); drafts count once you enter them there.`)
    }
  }

  return (
    <aside className="set-review" aria-labelledby="set-review-title" tabIndex={0}>
      {lead}
      <section className="panel">
        <h2 id="set-review-title" className="panel-title">
          Your set
        </h2>
        <p className="set-count">
          {filed.status === 'ready'
            ? `In Career Runway (mock data): ${n} of 3`
            : filed.status === 'error'
              ? "Submitted goals couldn't be loaded, so this count isn't shown."
              : 'Loading submitted goals…'}
        </p>
        {set.length === 0 ? (
          <p className="panel-empty">Your set appears here as you save goals.</p>
        ) : (
          <>
            <p className="set-caption">Across submitted goals and saved drafts</p>
            <ul className="coverage">
              {counts.map((c) => (
                <li key={c.label} className={c.count ? 'has-goals' : ''}>
                  <span>{c.label}</span>
                  <span className="coverage-count">{c.count}</span>
                </li>
              ))}
              {uncategorized > 0 && (
                <li className="has-goals is-quiet">
                  <span>Not categorized</span>
                  <span className="coverage-count">{uncategorized}</span>
                </li>
              )}
            </ul>
            {advice.length > 0 && (
              <ul className="advice">
                {advice.map((a) => (
                  <li key={a}>{a}</li>
                ))}
              </ul>
            )}
          </>
        )}
      </section>
      <section className="panel panel-tint" aria-labelledby="how-title">
        <h2 id="how-title" className="panel-title">
          How this works
        </h2>
        <p>
          Saved here is not the same as filed. Enter each goal in Career Runway by {ENTRY_DEADLINE}.
        </p>
        <p>Revisions are saved here only. Update the goal in Career Runway to change it there.</p>
        <p>The coach only drafts. Nothing it writes lands in your goals until you choose it, and nothing is kept until you Save.</p>
      </section>
    </aside>
  )
}
