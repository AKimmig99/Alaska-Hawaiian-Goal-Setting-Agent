import type { FocusItem } from '../api/types.ts'

/** "Where upskilling could help most": scripted from the Whole-team counts. Not a recommendation engine. */
export function FocusSummary({ focus }: { focus: FocusItem[] }) {
  return (
    <section className="panel focus-summary" aria-labelledby="focus-title">
      <h2 id="focus-title" className="panel-title">
        Where upskilling could help most
      </h2>
      {focus.length === 0 ? (
        <p>No single theme stands out yet: goals are spread across several themes.</p>
      ) : (
        <ul className="focus-list">
          {focus.map((f) => (
            <li key={f.themeId}>
              <p className="focus-head">
                <strong>{f.label}</strong>
                <span className="focus-count">
                  {f.people} of {f.total} people ({f.share}%)
                </span>
              </p>
              <p>{f.text}</p>
            </li>
          ))}
        </ul>
      )}
      <p className="focus-foot">
        Illustrative: scripted from the counts below, not a recommendation engine. Talk it through with your team before
        planning anything.
      </p>
    </section>
  )
}
