import { useCallback, useRef, useState } from 'react'
import { ApiError, api } from '../api/client.ts'
import type { CoachEvent, CoachSession, Persona } from '../api/types.ts'
import { prefersReducedMotion } from './usePrefersReducedMotion.ts'

export interface CoachSessionApi {
  session: CoachSession
  /** True while the coach is "thinking" about a reply. */
  thinking: boolean
  /** What the person just said, shown at once while the coach thinks. */
  echo: string | null
  /** Why the last turn failed, if it did. */
  error: string | null
  /** A short, non-error note about the last turn (e.g. the coach couldn't use an answer). */
  notice: string | null
  send: (event: CoachEvent, echo?: string) => void
  /** Forgets every conversation (Reset demo). */
  reset: () => void
}

function intro(personaId: string, reflectOn: string | null): CoachSession {
  return {
    id: '',
    personaId,
    step: 'intro',
    variant: 0,
    transcript: [],
    prompt: null,
    proposal: null,
    mode: reflectOn ? 'reflect' : 'goal',
    reflection: null,
  }
}

/**
 * One coach session per persona, or with `reflectOn` (a pattern id) one "Talk it through"
 * reflection per persona and pattern. The conversation itself lives on the server (the coach is
 * a scripted stub behind the API); this keeps the latest copy so closing and reopening resumes.
 */
export function useCoachSession(persona: Persona, reflectOn: string | null = null): CoachSessionApi {
  const [sessions, setSessions] = useState<Record<string, CoachSession>>({})
  const [pending, setPending] = useState<Record<string, string | null>>({})
  const [errors, setErrors] = useState<Record<string, string | null>>({})
  const [notices, setNotices] = useState<Record<string, string | null>>({})
  // A ref, not state, so a double-fired effect can't send twice.
  const inflight = useRef(new Set<string>())
  const generation = useRef(0)

  const pid = persona.id
  const key = reflectOn ? `${pid}|${reflectOn}` : pid
  const session = sessions[key] ?? intro(pid, reflectOn)

  const send = useCallback(
    (event: CoachEvent, echo?: string) => {
      if (inflight.current.has(key)) return
      inflight.current.add(key)
      const gen = generation.current
      setPending((p) => ({ ...p, [key]: echo ?? null }))
      setErrors((e) => ({ ...e, [key]: null }))
      setNotices((n) => ({ ...n, [key]: null }))
      const pace = prefersReducedMotion() ? 'reduced' : 'normal'

      const run = async (): Promise<{ next: CoachSession | null; notice: string | null }> => {
        let id = session.id || (await api.createSession(pid, reflectOn)).id
        try {
          const r = await api.sendEvent(pid, id, event, pace)
          if (r.changed) return { next: r.session, notice: null }
          // The coach didn't take a typed answer: say so rather than letting it vanish.
          return {
            next: null,
            notice: event.type === 'text' ? "The coach couldn't use that answer. Try a shorter one, or pick an option." : null,
          }
        } catch (e) {
          // The server forgot the conversation (restart or reset), or it moved on in another tab:
          // begin a fresh one, and say so.
          if (!(e instanceof ApiError) || (e.status !== 404 && e.status !== 409)) throw e
          id = (await api.createSession(pid, reflectOn)).id
          return {
            next: (await api.sendEvent(pid, id, { type: 'start' }, pace)).session,
            notice: 'The coach lost track of that conversation, so it started a new one. Your last answer wasn\'t used.',
          }
        }
      }

      run()
        .then(
          ({ next, notice }) => {
            if (gen !== generation.current) return
            if (next) setSessions((s) => ({ ...s, [key]: next }))
            if (notice) setNotices((n) => ({ ...n, [key]: notice }))
          },
          (e: Error) => {
            if (gen !== generation.current) return
            // 503: the coach was turned off (kill switch) or the app is in maintenance. Trying again won't help,
            // so the server's message is shown as it is.
            const message = e instanceof ApiError && e.status === 503 ? e.message : `${e.message} Try again.`
            setErrors((x) => ({ ...x, [key]: message }))
          },
        )
        .finally(() => {
          inflight.current.delete(key)
          setPending((p) => {
            const next = { ...p }
            delete next[key]
            return next
          })
        })
    },
    [pid, key, reflectOn, session.id],
  )

  const reset = useCallback(() => {
    generation.current += 1
    setSessions({})
    setErrors({})
    setNotices({})
  }, [])

  return {
    session,
    thinking: key in pending,
    echo: pending[key] ?? null,
    error: errors[key] ?? null,
    notice: notices[key] ?? null,
    send,
    reset,
  }
}
