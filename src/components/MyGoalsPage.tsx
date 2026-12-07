import { useCallback, useEffect, useRef, useState } from 'react'
import type { DraftProposal, FiledGoal, GoalPattern, Persona } from '../api/types.ts'
import { PLAN_YEAR, planName } from '../data/career-runway.ts'
import type { CareerRunwayApi } from '../hooks/useCareerRunway.ts'
import { useCoachSession, type CoachSessionApi } from '../hooks/useCoachSession.ts'
import type { GoalDrafts } from '../hooks/useGoalDrafts.ts'
import { useGoalPatterns } from '../hooks/useGoalPatterns.ts'
import { prefersReducedMotion } from '../hooks/usePrefersReducedMotion.ts'
import { applyHint, fieldsFromPast, planApply, startingPointHint, startingPointTarget } from '../lib/apply-proposal.ts'
import { isBlank } from '../lib/goal-form.ts'
import { reflectionTarget } from '../lib/patterns.ts'
import { DISCARD_CONFIRM, canApplyToRevision, effectiveRevision, revisionApplyHint } from '../lib/revision.ts'
import { CoachDialog } from './CoachDialog.tsx'
import { FiledGoals } from './FiledGoals.tsx'
import { GoalPatterns } from './GoalPatterns.tsx'
import type { Notice } from './GoalEditor.tsx'
import { GoalList } from './GoalList.tsx'
import { PastPeriods } from './PastPeriods.tsx'
import { RoleContextCard } from './RoleContextCard.tsx'
import { GoalConnections } from './GoalConnections.tsx'
import { SetReview } from './SetReview.tsx'

const APPLIED_NOTICE: Notice = { text: 'Draft added. Review it, then Save.', tone: 'accent' }
const APPLIED_TO_REVISION: Notice = { text: 'Draft added to your revision. Review it, then Save revision.', tone: 'accent' }

type CoachTarget = { kind: 'draft'; id: string } | { kind: 'revision'; ref: string }

interface Props {
  persona: Persona
  drafts: GoalDrafts
  filed: CareerRunwayApi
  coach: CoachSessionApi
}

/**
 * "My goals": the person's submitted goals (mock Career Runway data) with revisions, their drafts
 * for this period, and past periods. Self-contained so it can sit in a tab; App remounts it on
 * Reset demo to clear its page state.
 */
const DRAFTS_NOT_READY = "Your drafts haven't loaded yet, so there's nowhere to put this. Try again in a moment."
const SUBMITTED_NOT_READY =
  "Your submitted goals haven't loaded yet, so this can't go into your revision. Try again in a moment."

export function MyGoalsPage({ persona, drafts, filed, coach }: Props) {
  const [activeByPersona, setActiveByPersona] = useState<Record<string, string>>({})
  const [revisingByPersona, setRevisingByPersona] = useState<Record<string, string | null>>({})
  const [notices, setNotices] = useState<Record<string, Notice>>({})
  const [savingId, setSavingId] = useState<string | null>(null)
  const [savingRef, setSavingRef] = useState<string | null>(null)
  const [notesFor, setNotesFor] = useState<string | null>(null)
  const notesOffered = useRef(new Set<string>())
  const [coachOpen, setCoachOpen] = useState(false)
  const [coachTarget, setCoachTarget] = useState<CoachTarget | null>(null)
  const triggerRef = useRef<HTMLElement | null>(null)
  const descriptionRef = useRef<HTMLTextAreaElement>(null)
  const [focusDescription, setFocusDescription] = useState(false)
  // "Talk it through": a scripted reflection on a goal the person has come back to.
  const patterns = useGoalPatterns(persona.id)
  const [reflectOn, setReflectOn] = useState<GoalPattern | null>(null)
  const [reflectOpen, setReflectOpen] = useState(false)
  const reflection = useCoachSession(persona, reflectOn?.id ?? null)

  const goals = drafts.goals
  const stored = activeByPersona[persona.id]
  const activeGoalId =
    (stored && goals.some((g) => g.id === stored) ? stored : null) ??
    goals.find((g) => !g.savedAt)?.id ??
    goals[0]?.id ??
    null
  const activeRef = revisingByPersona[persona.id] ?? null

  const setActive = useCallback((id: string) => setActiveByPersona((a) => ({ ...a, [persona.id]: id })), [persona.id])
  const setRevising = useCallback(
    (ref: string | null) => setRevisingByPersona((a) => ({ ...a, [persona.id]: ref })),
    [persona.id],
  )

  // Switching person closes the second look offered for the previous person's goal.
  const [notesPersona, setNotesPersona] = useState(persona.id)
  if (notesPersona !== persona.id) {
    setNotesPersona(persona.id)
    setNotesFor(null)
  }

  useEffect(() => {
    if (!focusDescription) return
    setFocusDescription(false)
    const el = descriptionRef.current
    if (el) {
      el.focus()
      el.scrollIntoView({ block: 'center', behavior: prefersReducedMotion() ? 'auto' : 'smooth' })
    }
  }, [focusDescription, activeGoalId, activeRef])

  const setNotice = (key: string, notice: Notice) => setNotices((n) => ({ ...n, [key]: notice }))
  const clearNotice = (key: string) =>
    setNotices((n) => {
      if (!(key in n)) return n
      const next = { ...n }
      delete next[key]
      return next
    })

  // ---- Drafts ----
  const handleSave = async (id: string) => {
    if (savingId) return
    const goal = goals.find((g) => g.id === id)
    setSavingId(id)
    const failed = await drafts.save(id)
    setSavingId(null)
    if (failed) {
      setNotice(id, { text: failed, tone: 'danger' })
      return
    }
    clearNotice(id)
    if (goal && goal.source === 'self' && !notesOffered.current.has(id)) {
      notesOffered.current.add(id)
      setNotesFor(id)
    }
  }

  const removeGoal = async (id: string) => {
    if (savingId === id) return
    const i = goals.findIndex((g) => g.id === id)
    const g = goals[i]
    if (g && !isBlank(g) && !window.confirm(`Remove Goal ${i + 1}? This can't be undone.`)) return
    const failed = await drafts.remove(id)
    if (failed) setNotice(id, { text: failed, tone: 'danger' })
    else clearNotice(id)
  }

  const startFromPast = (past: FiledGoal) => {
    const id = drafts.applyFields(fieldsFromPast(past), startingPointTarget(goals))
    if (!id) return
    setRevising(null)
    setActive(id)
    setNotice(id, {
      text: `Copied from your ${past.planYear} goal (mock data). Dates are set to ${PLAN_YEAR}. Review it, then Save.`,
      tone: 'accent',
    })
    setFocusDescription(true)
  }

  // ---- Revisions of submitted goals ----
  const openRevision = (ref: string) => {
    filed.startRevision(ref)
    setRevising(ref)
  }

  // Focus goes back to the card's Revise button once the card is back.
  const [returnFocusTo, setReturnFocusTo] = useState<string | null>(null)
  useEffect(() => {
    if (!returnFocusTo || activeRef === returnFocusTo) return
    setReturnFocusTo(null)
    requestAnimationFrame(() => {
      const card = document.querySelector<HTMLElement>(`[aria-labelledby="filed-${returnFocusTo}-label"] button`)
      card?.focus()
    })
  }, [returnFocusTo, activeRef])

  const closeRevision = (ref: string) => {
    setRevising(null)
    setReturnFocusTo(ref)
  }

  const saveRevision = async (ref: string) => {
    if (savingRef) return
    setSavingRef(ref)
    const failed = await filed.save(ref)
    setSavingRef(null)
    if (failed) setNotice(ref, { text: failed, tone: 'danger' })
    else clearNotice(ref)
  }

  const discardRevision = async (ref: string) => {
    if (!window.confirm(DISCARD_CONFIRM)) return
    const failed = await filed.discard(ref)
    if (failed) {
      setNotice(ref, { text: failed, tone: 'danger' })
      return
    }
    clearNotice(ref)
    closeRevision(ref)
  }

  // ---- Coach ----
  const openCoach = (target: CoachTarget, trigger: HTMLElement) => {
    triggerRef.current = trigger
    setCoachTarget(target)
    setCoachOpen(true)
  }

  const closeCoach = () => {
    setCoachOpen(false)
    // Safari does not reliably restore focus when a modal dialog closes.
    requestAnimationFrame(() => triggerRef.current?.focus())
  }

  const revisionTarget = coachTarget?.kind === 'revision' ? filed.goal(coachTarget.ref) : null
  const revisionIndex = revisionTarget ? (filed.current?.goals.findIndex((g) => g.ref === revisionTarget.ref) ?? 0) : 0
  const draftTargetId = coachTarget?.kind === 'draft' ? coachTarget.id : null
  const draftsReady = drafts.status === 'ready'
  // A revision target whose submitted goal isn't loaded waits; it never falls back to a new draft.
  const revisionMissing = coachTarget?.kind === 'revision' && !revisionTarget
  const coachHint = revisionTarget
    ? revisionApplyHint(revisionTarget, effectiveRevision(revisionTarget, filed.revision(revisionTarget.ref)), `submitted goal ${revisionIndex + 1}`)
    : revisionMissing
      ? SUBMITTED_NOT_READY
      : draftsReady
        ? applyHint(goals, draftTargetId)
        : DRAFTS_NOT_READY
  const coachCanUse = revisionTarget
    ? canApplyToRevision(revisionTarget, effectiveRevision(revisionTarget, filed.revision(revisionTarget.ref)))
    : !revisionMissing && draftsReady && planApply(goals, draftTargetId).kind !== 'full'

  const applyDraft = (proposal: DraftProposal) => {
    if (coachTarget?.kind === 'revision') {
      if (!filed.applyProposal(coachTarget.ref, proposal)) return
      setRevising(coachTarget.ref)
      setNotice(coachTarget.ref, APPLIED_TO_REVISION)
    } else {
      if (!draftsReady) return
      const id = drafts.applyProposal(proposal, draftTargetId)
      if (!id) return
      setRevising(null)
      setActive(id)
      setNotice(id, APPLIED_NOTICE)
    }
    setCoachOpen(false)
    setFocusDescription(true)
  }

  // ---- Talk it through ----
  // Switching person closes a reflection opened for the previous person's pattern.
  const [reflectPersona, setReflectPersona] = useState(persona.id)
  if (reflectPersona !== persona.id) {
    setReflectPersona(persona.id)
    setReflectOn(null)
    setReflectOpen(false)
  }

  const openReflection = (pattern: GoalPattern, trigger: HTMLElement) => {
    triggerRef.current = trigger
    setReflectOn(pattern)
    setReflectOpen(true)
  }

  const closeReflection = () => {
    setReflectOpen(false)
    requestAnimationFrame(() => triggerRef.current?.focus())
  }

  const reflectTarget = reflectOn ? reflectionTarget(reflectOn) : { kind: 'draft' as const }
  const reflectFiled = reflectTarget.kind === 'revision' ? filed.goal(reflectTarget.ref) : null
  const reflectIndex = reflectFiled ? (filed.current?.goals.findIndex((g) => g.ref === reflectFiled.ref) ?? 0) : 0
  // A next step for a goal also submitted this period becomes a revision of it; otherwise a new
  // draft. If that submitted goal isn't loaded, it waits rather than landing in a new draft instead.
  const reflectWaiting = reflectTarget.kind === 'revision' && !reflectFiled
  const reflectHint = reflectWaiting
    ? SUBMITTED_NOT_READY
    : reflectFiled
      ? revisionApplyHint(reflectFiled, effectiveRevision(reflectFiled, filed.revision(reflectFiled.ref)), `submitted goal ${reflectIndex + 1}`)
      : draftsReady
        ? applyHint(goals, null)
        : DRAFTS_NOT_READY
  const reflectCanUse = reflectWaiting
    ? false
    : reflectFiled
      ? canApplyToRevision(reflectFiled, effectiveRevision(reflectFiled, filed.revision(reflectFiled.ref)))
      : draftsReady && planApply(goals, null).kind !== 'full'

  const applyNextStep = (proposal: DraftProposal) => {
    if (reflectWaiting) return
    if (reflectFiled) {
      if (!filed.applyProposal(reflectFiled.ref, proposal)) return
      setRevising(reflectFiled.ref)
      setNotice(reflectFiled.ref, APPLIED_TO_REVISION)
    } else {
      if (!draftsReady) return
      const id = drafts.applyProposal(proposal, null)
      if (!id) return
      setRevising(null)
      setActive(id)
      setNotice(id, APPLIED_NOTICE)
    }
    setReflectOpen(false)
    setFocusDescription(true)
  }

  const startingHint = startingPointHint(goals)
  return (
    <>
      <div className="page-head">
        <p className="eyebrow">{planName()} · Performance goals</p>
        <h1 className="page-title" tabIndex={-1}>
          Write your {PLAN_YEAR} performance goals
        </h1>
        <p className="page-sub">
          Write them yourself, or ask the coach to help you think it through. Drafts and revisions stay here until you enter
          them in Career Runway.
        </p>
      </div>

      <RoleContextCard key={persona.id} persona={persona} />

      <div className="workspace">
        <div className="workspace-main">
          <FiledGoals
            filed={filed}
            activeRef={activeRef}
            savingRef={savingRef}
            notices={notices}
            descriptionRef={descriptionRef}
            onRevise={(ref) => openRevision(ref)}
            onChange={filed.update}
            onSave={saveRevision}
            onCoach={(ref, el) => openCoach({ kind: 'revision', ref }, el)}
            onDiscard={discardRevision}
            onClose={closeRevision}
          />

          {drafts.status === 'ready' ? (
            <GoalList
              goals={goals}
              activeGoalId={activeGoalId}
              isDirty={drafts.isDirty}
              notices={notices}
              savingId={savingId}
              notesFor={notesFor}
              personaId={persona.id}
              descriptionRef={activeRef ? { current: null } : descriptionRef}
              onActivate={setActive}
              onChange={(id, patch) => drafts.update(id, patch)}
              onSave={handleSave}
              onCoach={(id, el) => openCoach({ kind: 'draft', id }, el)}
              onRemove={removeGoal}
              onAdd={() => {
                const id = drafts.add()
                if (id) {
                  setActive(id)
                  setFocusDescription(true)
                }
              }}
              onDismissNotes={() => setNotesFor(null)}
            />
          ) : drafts.status === 'loading' ? (
            <p className="status-line" role="status">
              Loading {persona.firstName}'s drafts…
            </p>
          ) : (
            <div className="status-panel" role="alert">
              <p>{drafts.error}</p>
              <button type="button" className="btn btn-secondary btn-sm" onClick={drafts.reload}>
                Try again
              </button>
            </div>
          )}

          <PastPeriods
            periods={filed.past}
            status={filed.status}
            hint={startingHint}
            canCopy={drafts.status === 'ready' && planApply(goals, startingPointTarget(goals)).kind !== 'full'}
            onUse={startFromPast}
            lead={<GoalPatterns key={persona.id} patterns={patterns} onTalk={openReflection} />}
          />
        </div>
        <SetReview lead={<GoalConnections key={persona.id} persona={persona} />} saved={drafts.saved} filed={filed} />
      </div>

      <CoachDialog
        open={coachOpen}
        coach={coach}
        applyHint={coachHint}
        canUse={coachCanUse}
        onClose={closeCoach}
        onUse={applyDraft}
      />

      <CoachDialog
        open={reflectOpen && reflectOn !== null}
        coach={reflection}
        applyHint={reflectHint}
        canUse={reflectCanUse}
        onClose={closeReflection}
        onUse={applyNextStep}
        idBase="reflect"
      />
    </>
  )
}
