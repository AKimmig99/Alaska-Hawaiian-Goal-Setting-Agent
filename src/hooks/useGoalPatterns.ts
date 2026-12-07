import { useCallback, useEffect, useRef, useState } from 'react'
import { api } from '../api/client.ts'
import type { GoalPattern } from '../api/types.ts'
import { parseDismissed, visibleThreads } from '../lib/patterns.ts'
import { PATTERNS_DISMISSED_PREFIX, prefKeys } from '../lib/prefs.ts'

// Goals the person has come back to across periods (their own only), and which of those they
// said aren't the same goal. Dismissals live in this browser as goal refs, never free text.

interface PersonaPatterns {
  status: 'loading' | 'ready' | 'error'
  threads: GoalPattern[]
}

export interface GoalPatternsApi {
  status: PersonaPatterns['status']
  /** Patterns not hidden by the person. */
  threads: GoalPattern[]
  hiddenCount: number
  dismiss: (key: string) => void
  /** Brings back the most recently hidden pattern. */
  undo: () => void
  restoreAll: () => void
  /** After an error: ask again. */
  retry: () => void
}

function readDismissed(personaId: string): string[] {
  try {
    return parseDismissed(JSON.parse(localStorage.getItem(prefKeys.patternsDismissed(personaId)) ?? '[]'))
  } catch {
    return []
  }
}

function writeDismissed(personaId: string, keys: string[]): void {
  try {
    if (keys.length) localStorage.setItem(prefKeys.patternsDismissed(personaId), JSON.stringify(keys))
    else localStorage.removeItem(prefKeys.patternsDismissed(personaId))
  } catch {
    // Storage blocked or full: the pattern stays hidden for this visit only.
  }
}

/** Reset demo: forget every person's hidden patterns. */
export function clearPatternDismissals(): void {
  try {
    for (const key of Object.keys(localStorage)) if (key.startsWith(PATTERNS_DISMISSED_PREFIX)) localStorage.removeItem(key)
  } catch {
    // Nothing to clear.
  }
}

export function useGoalPatterns(personaId: string): GoalPatternsApi {
  const [state, setState] = useState<Record<string, PersonaPatterns>>({})
  const [dismissed, setDismissed] = useState<Record<string, string[]>>({})
  const mine = state[personaId] ?? { status: 'loading', threads: [] }
  const hidden = dismissed[personaId] ?? []

  // Fetched once per person. A ref, not state, marks the request, so setting state can't cancel it.
  const requested = useRef(new Set<string>())
  const [attempt, setAttempt] = useState(0)
  useEffect(() => {
    if (requested.current.has(personaId)) return
    requested.current.add(personaId)
    setDismissed((d) => ({ ...d, [personaId]: readDismissed(personaId) }))
    api.goalPatterns(personaId).then(
      (r) => setState((s) => ({ ...s, [personaId]: { status: 'ready', threads: r.threads } })),
      () => setState((s) => ({ ...s, [personaId]: { status: 'error', threads: [] } })),
    )
  }, [personaId, attempt])

  const setHidden = useCallback(
    (fn: (keys: string[]) => string[]) =>
      setDismissed((d) => {
        const next = fn(d[personaId] ?? [])
        writeDismissed(personaId, next)
        return { ...d, [personaId]: next }
      }),
    [personaId],
  )

  const visible = visibleThreads(mine.threads, hidden)
  return {
    status: mine.status,
    threads: visible,
    hiddenCount: mine.threads.length - visible.length,
    dismiss: (key) => setHidden((keys) => (keys.includes(key) ? keys : [...keys, key])),
    undo: () => setHidden((keys) => keys.slice(0, -1)),
    restoreAll: () => setHidden(() => []),
    retry: () => {
      requested.current.delete(personaId)
      setState((s) => ({ ...s, [personaId]: { status: 'loading', threads: [] } }))
      setAttempt((n) => n + 1)
    },
  }
}
