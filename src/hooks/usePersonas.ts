import { useCallback, useEffect, useState } from 'react'
import { api, setSignedIn } from '../api/client.ts'
import type { PersonasResponse } from '../api/types.ts'

export type PersonasState =
  | { status: 'loading' }
  | { status: 'error'; message: string; retry: () => void }
  | { status: 'ready'; data: PersonasResponse; signedIn: boolean; admin: boolean }

/** Where the browser goes to sign in, and comes back to. */
export const signInUrl = (returnTo: string) => `/api/auth/login?return_to=${encodeURIComponent(returnTo)}`

/**
 * Who the person is. With sign-in configured: the signed-in person alone, or a redirect to sign in. Without it:
 * the stubbed picker, the four demo people from the server.
 */
export function usePersonas(): PersonasState {
  const [state, setState] = useState<PersonasState>({ status: 'loading' })
  const [attempt, setAttempt] = useState(0)
  const retry = useCallback(() => {
    setState({ status: 'loading' })
    setAttempt((n) => n + 1)
  }, [])

  useEffect(() => {
    let live = true
    api
      .me()
      .then(async (me) => {
        if (me.signInConfigured && !me.authenticated) {
          window.location.assign(signInUrl(window.location.pathname + window.location.hash))
          return null // the page is leaving; keep showing "loading"
        }
        setSignedIn(me.authenticated)
        // `admin` only decides whether the Admin tab shows; the server checks the group on every admin request.
        return { data: await api.personas(), signedIn: me.authenticated, admin: me.authenticated && me.admin === true }
      })
      .then(
        (ready) => live && ready && setState({ status: 'ready', ...ready }),
        (e: Error) => live && setState({ status: 'error', message: e.message, retry }),
      )
    return () => {
      live = false
    }
  }, [attempt, retry])

  return state
}
