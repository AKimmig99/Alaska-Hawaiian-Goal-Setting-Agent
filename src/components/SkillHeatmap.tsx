import type { TeamInsights } from '../api/types.ts'
import { LEGEND, cellDetail, cellSrText, cellText, heatLevel } from '../lib/heatmap.ts'

/**
 * Skill theme × team group. A real table, so it is its own screen-reader alternative: each cell is
 * read with its row and column headers. Every visible cell carries its number, never colour alone.
 */
export function SkillHeatmap({ insights }: { insights: TeamInsights }) {
  const { columns, rows } = insights
  return (
    <>
      <div className="heatmap-scroll" role="region" aria-labelledby="heatmap-caption" tabIndex={0}>
        <table className="heatmap">
          <caption id="heatmap-caption">
            Share of people with at least one submitted goal in each skill theme. Each person can count in more than one
            theme.
          </caption>
          <thead>
            <tr>
              <th scope="col" className="heatmap-corner">
                Skill theme
              </th>
              {columns.map((c, i) => (
                <th key={c.id} scope="col" className={i === 0 ? 'heatmap-whole' : undefined}>
                  <span className="heatmap-col">{c.label}</span>
                  <span className="heatmap-col-meta">
                    {c.hidden ? 'Fewer than 5 people' : `${c.people} ${c.people === 1 ? 'person' : 'people'}`}
                  </span>
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.theme.id}>
                <th scope="row">
                  <span className="heatmap-theme">{r.theme.label}</span>
                  <span className="heatmap-theme-desc">{r.theme.description}</span>
                </th>
                {r.cells.map((cell, i) => {
                  const column = columns[i]
                  const level = heatLevel(cell.share)
                  const detail = cellDetail(cell, column)
                  return (
                    <td
                      key={cell.columnId}
                      className={`heat-cell${i === 0 ? ' heatmap-whole' : ''}${cell.hidden ? ' is-hidden' : ''}`}
                      data-level={level ?? undefined}
                    >
                      <span aria-hidden="true" className="heat-value">
                        {cellText(cell, column)}
                      </span>
                      {detail && (
                        <span aria-hidden="true" className="heat-detail">
                          {detail}
                        </span>
                      )}
                      <span className="sr-only">{cellSrText(cell, column)}</span>
                    </td>
                  )
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <ul className="heat-legend" aria-label="Legend">
        {LEGEND.map((l) => (
          <li key={l.key}>
            <span
              className={`heat-swatch${l.hidden ? ' is-hidden' : ''}${l.glyph ? ' heat-swatch-glyph' : ''}`}
              data-level={l.level ?? undefined}
              aria-hidden="true"
            >
              {l.glyph}
            </span>
            {l.label}
          </li>
        ))}
      </ul>
    </>
  )
}
