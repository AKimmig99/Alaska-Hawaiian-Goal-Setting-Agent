import { useCallback, useEffect, useRef, useState } from 'react'
import { api } from '../api/client.ts'
import type { DraftProposal } from '../api/types.ts'
import { MAX_GOALS, applyFields as applyFieldsTo, applyProposal as applyTo, type GoalFields } from '../lib/apply-proposal.ts'
import { newUuid } from '../lib/uuid.ts'
import { emptyGoal, isBlank, sameContent, type GoalDraft } from '../lib/goal-form.ts'

function newId(): string {
  return newUuid()
}

interface PersonaGoals {
  status: 'loading' | 'ready' | 'error'
  error: string | null
  /** What the editor shows, including unsaved edits. Survives persona switches in memory. */
  working: GoalDraft[]
  /** What the server holds. Saved here is not filed in Career Runway. */
  saved: GoalDraft[]
}

function isGoalDirty(goal: GoalDraft, saved: readonly GoalDraft[]): boolean {
  const s = saved.find((x) => x.id === goal.id)
  return s ? !sameContent(goal, s) : !isBlank(goal)
}

const LOADING: PersonaGoals = { status: 'loading', error: null, working: [], saved: [] }

export interface GoalDrafts {
  status: PersonaGoals['status']
  error: string | null
  goals: GoalDraft[]
  saved: GoalDraft[]
  isDirty: (goalId: string) => boolean
  update: (goalId: string, patch: Partial<GoalDraft>) => void
  /** Resolves to a reason when the save failed, else null. */
  save: (goalId: string) => Promise<string | null>
  add: () => string | null
  remove: (goalId: string) => Promise<string | null>
  /** Fills a truly empty target or adds a goal; null when there is no room. Nothing is saved. */
  applyProposal: (proposal: DraftProposal, targetGoalId: string | null) => string | null
  /** Same rule as applyProposal, for any fields (e.g. a past goal as a starting point). */
  applyFields: (fields: GoalFields, targetGoalId: string | null) => string | null
  resetDemo: () => Promise<string | null>
  reload: () => void
}

export function useGoalDrafts(personaId: string): GoalDrafts {
  const [state, setState] = useState<Record<string, PersonaGoals>>({})
  const mine = state[personaId] ?? LOADING
  // Bumped by Reset demo: a load or save that lands afterwards is stale and must not write back
  // (it would recreate a person's entry and wedge them on "Loading").
  const generation = useRef(0)

  const setFor = useCallback(
    (pid: string, fn: (g: PersonaGoals) => PersonaGoals) => setState((s) => ({ ...s, [pid]: fn(s[pid] ?? LOADING) })),
    [],
  )
  /** Like setFor, but only while the generation it was captured in is still current. */
  const setForIfCurrent = useCallback(
    (gen: number, pid: string, fn: (g: PersonaGoals) => PersonaGoals) => {
      if (gen === generation.current) setFor(pid, fn)
    },
    [setFor],
  )

  const load = useCallback(
    (pid: string) => {
      const gen = generation.current
      setFor(pid, (g) => ({ ...g, status: 'loading', error: null }))
      api.drafts(pid).then(
        (saved) =>
          setForIfCurrent(gen, pid, () => ({ status: 'ready', error: null, saved, working: saved.length ? saved : [emptyGoal(newId())] })),
        (e: Error) => setForIfCurrent(gen, pid, (g) => ({ ...g, status: 'error', error: e.message })),
      )
    },
    [setFor, setForIfCurrent],
  )

  // Load each person's saved drafts the first time they are shown.
  const known = personaId in state
  useEffect(() => {
    if (!known) load(personaId)
  }, [known, personaId, load])

  const anyDirty = Object.values(state).some((g) => g.working.some((w) => isGoalDirty(w, g.saved)))
  useEffect(() => {
    if (!anyDirty) return
    const warn = (e: BeforeUnloadEvent) => {
      e.preventDefault()
      e.returnValue = ''
    }
    window.addEventListener('beforeunload', warn)
    return () => window.removeEventListener('beforeunload', warn)
  }, [anyDirty])

  const update = useCallback(
    (goalId: string, patch: Partial<GoalDraft>) =>
      setFor(personaId, (g) => ({
        ...g,
        working: g.working.map((w) => {
          if (w.id !== goalId) return w
          const next = { ...w, ...patch }
          if (w.source === 'coach' && !sameContent(w, next)) next.source = 'coach-edited'
          return next
        }),
      })),
    [personaId, setFor],
  )

  const save = useCallback(
    async (goalId: string): Promise<string | null> => {
      const goal = mine.working.find((w) => w.id === goalId)
      if (!goal) return null
      const gen = generation.current
      // Saved goals in screen order, this one included, so the server keeps the page's order.
      const savedIds = new Set([...mine.saved.map((s) => s.id), goalId])
      const order = mine.working.filter((w) => savedIds.has(w.id)).map((w) => w.id)
      try {
        const stored = await api.saveDraft(personaId, goal, order)
        setForIfCurrent(gen, personaId, (g) => {
          const working = g.working.map((w) => (w.id === goalId ? { ...w, savedAt: stored.savedAt } : w))
          // Keep the saved list in the order the person sees.
          const savedIds = new Set([...g.saved.map((s) => s.id), goalId])
          const saved = working
            .filter((w) => savedIds.has(w.id))
            .map((w) => (w.id === goalId ? stored : (g.saved.find((s) => s.id === w.id) ?? w)))
          return { ...g, working, saved }
        })
        return null
      } catch (e) {
        return (e as Error).message
      }
    },
    [mine.working, mine.saved, personaId, setForIfCurrent],
  )

  const add = useCallback((): string | null => {
    if (mine.working.length >= MAX_GOALS) return null
    const id = newId()
    setFor(personaId, (g) => ({ ...g, working: [...g.working, emptyGoal(id)] }))
    return id
  }, [mine.working.length, personaId, setFor])

  const remove = useCallback(
    async (goalId: string): Promise<string | null> => {
      const gen = generation.current
      if (mine.saved.some((s) => s.id === goalId)) {
        try {
          await api.deleteDraft(personaId, goalId)
        } catch (e) {
          return (e as Error).message
        }
      }
      setForIfCurrent(gen, personaId, (g) => {
        const working = g.working.filter((w) => w.id !== goalId)
        return { ...g, saved: g.saved.filter((s) => s.id !== goalId), working: working.length ? working : [emptyGoal(newId())] }
      })
      return null
    },
    [mine.saved, personaId, setForIfCurrent],
  )

  const applyProposal = useCallback(
    (proposal: DraftProposal, targetGoalId: string | null): string | null => {
      const result = applyTo(mine.working, proposal, targetGoalId, newId)
      if (!result) return null
      setFor(personaId, (g) => ({ ...g, working: result.goals }))
      return result.id
    },
    [mine.working, personaId, setFor],
  )

  const applyFields = useCallback(
    (fields: GoalFields, targetGoalId: string | null): string | null => {
      const result = applyFieldsTo(mine.working, fields, targetGoalId, newId)
      if (!result) return null
      setFor(personaId, (g) => ({ ...g, working: result.goals }))
      return result.id
    },
    [mine.working, personaId, setFor],
  )

  const resetDemo = useCallback(async (): Promise<string | null> => {
    try {
      await api.resetDemo(personaId)
    } catch (e) {
      return (e as Error).message
    }
    generation.current += 1
    setState({})
    return null
  }, [personaId])

  const isDirty = useCallback(
    (goalId: string) => {
      const w = mine.working.find((x) => x.id === goalId)
      return w ? isGoalDirty(w, mine.saved) : false
    },
    [mine],
  )

  return {
    status: mine.status,
    error: mine.error,
    goals: mine.working,
    saved: mine.saved,
    isDirty,
    update,
    save,
    add,
    remove,
    applyProposal,
    applyFields,
    resetDemo,
    reload: () => load(personaId),
  }
}
