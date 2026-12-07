import { api } from '../api/client.ts'
import { useApiResource } from '../hooks/useApiResource.ts'
import { sourceText } from '../lib/sources.ts'

/** Where the page's data comes from, per connector, and whether each is mock. */
export function SourcesStrip() {
  const { state } = useApiResource('/connectors/status', () => api.connectorsStatus())
  if (state.status !== 'ready') return null
  return (
    <p className="sources-strip">
      <span className="sources-label">Sources</span>
      {state.data.map((c) => (
        <span key={c.id} className={`chip chip-mock${c.stale ? ' chip-warn' : ''}`} title={c.what}>
          {sourceText(c)}
        </span>
      ))}
    </p>
  )
}
