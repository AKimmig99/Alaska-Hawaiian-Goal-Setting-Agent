import { useCallback, useEffect, useRef, useState } from 'react'
import { api } from '../api/client.ts'
import type { CareerRunwayGoals, DraftProposal, FiledGoal, FiledPeriod } from '../api/types.ts'
import { fieldsFromProposal } from '../lib/apply-proposal.ts'
import { sameContent, type GoalDraft } from '../lib/goal-form.ts'
import { canApplyToRevision, effectiveRevision, revisionFrom } from '../lib/revision.ts'

// Goals already submitted in Career Runway (mock data, read-only) and the person's revisions of
// the current period's ones. A revision is saved here only; the submitted goal never changes.

interface PersonaFiled {
  status: 'loading' | 'ready' | 'error'
  error: string | null
  data: CareerRunwayGoals | null
  /** Open revisions, including unsaved edits, by the submitted goal's ref. */
  working: Record<string, GoalDraft>
}

const LOADING: PersonaFiled = { status: 'loading', error: null, data: null, working: {} }

function findGoal(data: CareerRunwayGoals | null, ref: string): FiledGoal | null {
  for (const p of data?.periods ?? []) {
    const g = p.goals.find((x) => x.ref === ref)
    if (g) return g
  }
  return null
}

function withRevision(data: CareerRunwayGoals, ref: string, revision: FiledGoal['revision']): CareerRunwayGoals {
  return {
    ...data,
    periods: data.periods.map((p) => ({ ...p, goals: p.goals.map((g) => (g.ref === ref ? { ...g, revision } : g)) })),
  }
}

/** The baseline a revision is compared with to decide whether it has unsaved edits. */
function baseline(goal: FiledGoal): GoalDraft {
  return revisionFrom(goal)
}

export interface CareerRunwayApi {
  status: PersonaFiled['status']
  error: string | null
  sourceLabel: string
  current: FiledPeriod | null
  past: FiledPeriod[]
  /** Submitted goals this period: the only ones that count toward Career Runway's three. */
  submittedCount: number
  goal: (ref: string) => FiledGoal | null
  revision: (ref: string) => GoalDraft | null
  isDirty: (ref: string) => boolean
  startRevision: (ref: string) => void
  update: (ref: string, patch: Partial<GoalDraft>) => void
  save: (ref: string) => Promise<string | null>
  discard: (ref: string) => Promise<string | null>
  /** Puts the coach's draft in an unedited revision. Returns false when it can't. Nothing is saved. */
  applyProposal: (ref: string, proposal: DraftProposal) => boolean
  resetLocal: () => void
  reload: () => void
}

export function useCareerRunway(personaId: string): CareerRunwayApi {
  const [state, setState] = useState<Record<string, PersonaFiled>>({})
  const mine = state[personaId] ?? LOADING
  // Bumped on reset, so a request that lands afterwards can't write stale state back.
  const generation = useRef(0)

  const setFor = useCallback(
    (pid: string, fn: (g: PersonaFiled) => PersonaFiled) => setState((s) => ({ ...s, [pid]: fn(s[pid] ?? LOADING) })),
    [],
  )
  const setForIfCurrent = useCallback(
    (gen: number, pid: string, fn: (g: PersonaFiled) => PersonaFiled) => {
      if (gen === generation.current) setFor(pid, fn)
    },
    [setFor],
  )

  const load = useCallback(
    (pid: string) => {
      const gen = generation.current
      setFor(pid, (g) => ({ ...g, status: 'loading', error: null }))
      api.careerRunwayGoals(pid).then(
        (data) => setForIfCurrent(gen, pid, (g) => ({ ...g, status: 'ready', error: null, data })),
        (e: Error) => setForIfCurrent(gen, pid, (g) => ({ ...g, status: 'error', error: e.message })),
      )
    },
    [setFor, setForIfCurrent],
  )

  const known = personaId in state
  useEffect(() => {
    if (!known) load(personaId)
  }, [known, personaId, load])

  const dirtyIn = (f: PersonaFiled, ref: string): boolean => {
    const w = f.working[ref]
    const g = findGoal(f.data, ref)
    return !!w && !!g && !sameContent(w, baseline(g))
  }

  const anyDirty = Object.values(state).some((f) => Object.keys(f.working).some((ref) => dirtyIn(f, ref)))
  useEffect(() => {
    if (!anyDirty) return
    const warn = (e: BeforeUnloadEvent) => {
      e.preventDefault()
      e.returnValue = ''
    }
    window.addEventListener('beforeunload', warn)
    return () => window.removeEventListener('beforeunload', warn)
  }, [anyDirty])

  const startRevision = useCallback(
    (ref: string) =>
      setFor(personaId, (f) => {
        const g = findGoal(f.data, ref)
        if (!g || f.working[ref]) return f
        return { ...f, working: { ...f.working, [ref]: revisionFrom(g) } }
      }),
    [personaId, setFor],
  )

  const update = useCallback(
    (ref: string, patch: Partial<GoalDraft>) =>
      setFor(personaId, (f) => {
        const w = f.working[ref]
        if (!w) return f
        const next = { ...w, ...patch }
        if (w.source === 'coach' && !sameContent(w, next)) next.source = 'coach-edited'
        return { ...f, working: { ...f.working, [ref]: next } }
      }),
    [personaId, setFor],
  )

  const save = useCallback(
    async (ref: string): Promise<string | null> => {
      const w = mine.working[ref]
      if (!w) return null
      const gen = generation.current
      try {
        const stored = await api.saveRevision(personaId, ref, w)
        setForIfCurrent(gen, personaId, (f) => ({
          ...f,
          data: f.data ? withRevision(f.data, ref, stored) : f.data,
          working: f.working[ref] ? { ...f.working, [ref]: { ...f.working[ref], savedAt: stored.savedAt } } : f.working,
        }))
        return null
      } catch (e) {
        return (e as Error).message
      }
    },
    [mine.working, personaId, setForIfCurrent],
  )

  const discard = useCallback(
    async (ref: string): Promise<string | null> => {
      const gen = generation.current
      if (findGoal(mine.data, ref)?.revision) {
        try {
          await api.discardRevision(personaId, ref)
        } catch (e) {
          return (e as Error).message
        }
      }
      setForIfCurrent(gen, personaId, (f) => {
        const working = { ...f.working }
        delete working[ref]
        return { ...f, working, data: f.data ? withRevision(f.data, ref, null) : f.data }
      })
      return null
    },
    [mine.data, personaId, setForIfCurrent],
  )

  const applyProposal = useCallback(
    (ref: string, proposal: DraftProposal): boolean => {
      const g = findGoal(mine.data, ref)
      if (!g || !canApplyToRevision(g, effectiveRevision(g, mine.working[ref] ?? null))) return false
      const base = mine.working[ref] ?? revisionFrom(g)
      setFor(personaId, (f) => ({ ...f, working: { ...f.working, [ref]: { ...base, ...fieldsFromProposal(proposal) } } }))
      return true
    },
    [mine.data, mine.working, personaId, setFor],
  )

  const resetLocal = useCallback(() => {
    generation.current += 1
    setState({})
  }, [])

  const periods = mine.data?.periods ?? []
  const current = periods.find((p) => p.current) ?? null
  return {
    status: mine.status,
    error: mine.error,
    sourceLabel: mine.data?.sourceLabel ?? 'Mock Career Runway data',
    current,
    past: periods.filter((p) => !p.current),
    submittedCount: current?.goals.length ?? 0,
    goal: (ref) => findGoal(mine.data, ref),
    revision: (ref) => mine.working[ref] ?? null,
    isDirty: (ref) => dirtyIn(mine, ref),
    startRevision,
    update,
    save,
    discard,
    applyProposal,
    resetLocal,
    reload: () => load(personaId),
  }
}
