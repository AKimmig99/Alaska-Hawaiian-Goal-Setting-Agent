import { useCallback, useEffect, useRef, useState } from 'react'

export type Resource<T> =
  | { status: 'loading' }
  | { status: 'error'; message: string; httpStatus: number }
  | { status: 'ready'; data: T }

export interface ResourceApi<T> {
  state: Resource<T>
  retry: () => void
}

/**
 * Loads one read-only resource, keyed by a string (e.g. "ken:/team/people/noor"). A response
 * that arrives after the key changed is dropped, so switching person or view never shows stale data.
 */
export function useApiResource<T>(key: string | null, load: () => Promise<T>): ResourceApi<T> {
  const [state, setState] = useState<{ key: string | null; attempt: number; value: Resource<T> }>({
    key,
    attempt: 0,
    value: { status: 'loading' },
  })
  const [attempt, setAttempt] = useState(0)
  // The latest loader; the key, not the closure, identifies the request.
  const loadRef = useRef(load)
  useEffect(() => {
    loadRef.current = load
  })

  // A new key (or a retry) starts from loading, during render rather than after a stale paint.
  if (state.key !== key || state.attempt !== attempt) {
    setState({ key, attempt, value: { status: 'loading' } })
  }

  useEffect(() => {
    if (key === null) return
    let live = true
    loadRef.current().then(
      (data) => live && setState({ key, attempt, value: { status: 'ready', data } }),
      (e: Error & { status?: number }) =>
        live && setState({ key, attempt, value: { status: 'error', message: e.message, httpStatus: e.status ?? 0 } }),
    )
    return () => {
      live = false
    }
  }, [key, attempt])

  const retry = useCallback(() => setAttempt((n) => n + 1), [])
  return { state: state.key === key && state.attempt === attempt ? state.value : { status: 'loading' }, retry }
}
