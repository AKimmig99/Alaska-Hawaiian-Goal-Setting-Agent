import { useCallback, useEffect, useState } from 'react'
import { hashFor, parseHash, type View } from '../lib/routes.ts'

/** The current view from location.hash. Navigating pushes history, so Back works. */
export function useHashRoute(hasTeam: boolean, isAdmin = false): [View, (view: View, replace?: boolean) => void] {
  const [hash, setHash] = useState(() => window.location.hash)

  useEffect(() => {
    const onChange = () => setHash(window.location.hash)
    window.addEventListener('hashchange', onChange)
    return () => window.removeEventListener('hashchange', onChange)
  }, [])

  const view = parseHash(hash, hasTeam, isAdmin)

  // A URL this person can't see (an individual on #/insights, say) is quietly normalized.
  const canonical = hashFor(view)
  useEffect(() => {
    if (window.location.hash !== canonical) {
      window.history.replaceState(null, '', canonical)
      setHash(canonical)
    }
  }, [canonical, hash])

  const navigate = useCallback((next: View, replace = false) => {
    const target = hashFor(next)
    if (window.location.hash === target) return
    if (replace) window.history.replaceState(null, '', target)
    else window.history.pushState(null, '', target)
    setHash(target)
  }, [])

  return [view, navigate]
}
