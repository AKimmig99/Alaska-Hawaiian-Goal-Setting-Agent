import arrowLeftIcon from '@alaskaairux/icons/dist/icons/interface/arrow-left.mjs'
import restartIcon from '@alaskaairux/icons/dist/icons/terminal/round-trip-arrows.mjs'
import xIcon from '@alaskaairux/icons/dist/icons/interface/x-lg.mjs'
import { Icon } from './Icon'
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type SyntheticEvent } from 'react'
import type { CoachMessage, DraftProposal } from '../api/types.ts'
import type { CoachSessionApi } from '../hooks/useCoachSession.ts'
import { usePrefersReducedMotion } from '../hooks/usePrefersReducedMotion.ts'
import { progressFor } from '../lib/coach-progress.ts'
import { REFLECT_TITLE } from '../lib/patterns.ts'
import { ChatMessage } from './ChatMessage.tsx'
import { DraftCard } from './DraftCard.tsx'
import { QuickReplies } from './QuickReplies.tsx'
import { TypingIndicator } from './TypingIndicator.tsx'

interface Props {
  open: boolean
  coach: CoachSessionApi
  applyHint: string
  canUse: boolean
  onClose: () => void
  onUse: (proposal: DraftProposal) => void
  /** Prefix for element ids, so two dialogs (the goal coach and the reflection) can share a page. */
  idBase?: string
}

/** Where the coach's latest run of lines starts (after the person last spoke). */
function latestRunStart(transcript: readonly CoachMessage[]): number {
  let i = transcript.length
  while (i > 0 && transcript[i - 1].role === 'coach') i--
  return i
}

export function CoachDialog({ open, coach, applyHint, canUse, onClose, onUse, idBase = 'coach' }: Props) {
  const dialogRef = useRef<HTMLDialogElement>(null)
  const scrollRef = useRef<HTMLDivElement>(null)
  const listRef = useRef<HTMLOListElement>(null)
  const firstOptionRef = useRef<HTMLElement | null>(null)
  const draftHeadingRef = useRef<HTMLHeadingElement>(null)
  const idleRef = useRef<HTMLParagraphElement>(null)
  const pressedOnBackdrop = useRef(false)
  const reducedMotion = usePrefersReducedMotion()
  const { session, thinking, echo, error, notice, send } = coach
  // Message ids restart with each server session, so key them by session too.
  const keyOf = useCallback((m: CoachMessage) => `${session.id}:${m.id}`, [session.id])

  // Messages already shown in full. Anything newer reveals word by word, one at a time.
  const [revealed, setRevealed] = useState<ReadonlySet<string>>(() => new Set())
  const [announcement, setAnnouncement] = useState('')
  const wantFocus = useRef(false)
  // Where the current coach turn starts in the transcript. It moves on every action the person
  // takes (including "Try another angle", which adds no line of theirs), so lines already
  // spoken are never described again.
  const [turnStart, setTurnStart] = useState(0)
  // A new server session (after a reset, restart or another tab moved on) starts its own
  // transcript, so the turn restarts at its first line and the new intro is read.
  const [turnSessionId, setTurnSessionId] = useState(session.id)
  if (session.id !== turnSessionId) {
    setTurnSessionId(session.id)
    setTurnStart(0)
  }

  // Opening marks the existing transcript as already shown, before anything renders, so a
  // resumed conversation neither replays nor re-announces.
  const [wasOpen, setWasOpen] = useState(open)
  if (open !== wasOpen) {
    setWasOpen(open)
    if (open) {
      setRevealed(new Set(session.transcript.map(keyOf)))
      setTurnStart(latestRunStart(session.transcript))
    }
  }

  const act = useCallback(
    (event: Parameters<typeof send>[0], said?: string) => {
      setTurnStart(session.transcript.length)
      send(event, said)
    },
    [send, session.transcript.length],
  )

  // Open and close the native modal.
  useLayoutEffect(() => {
    const d = dialogRef.current
    if (!d) return
    if (open && !d.open) {
      wantFocus.current = true
      d.showModal()
    } else if (!open && d.open) {
      d.close()
    }
  }, [open])

  // First open for this person: start the conversation.
  useEffect(() => {
    if (open && session.step === 'intro' && !thinking && !error) send({ type: 'start' })
  }, [open, session.step, thinking, error, send])

  const pending = useMemo(
    () => (open ? session.transcript.filter((m) => m.role === 'coach' && !revealed.has(keyOf(m))) : []),
    [open, session.transcript, revealed, keyOf],
  )
  const animatingId = reducedMotion ? null : (pending[0]?.id ?? null)
  const settled = pending.length === 0 && !thinking

  // Under reduced motion, new messages show at once.
  useEffect(() => {
    if (reducedMotion && pending.length) {
      setRevealed((r) => new Set([...r, ...pending.map(keyOf)]))
    }
  }, [reducedMotion, pending, keyOf])

  const onRevealed = useCallback((id: string) => setRevealed((r) => new Set([...r, `${session.id}:${id}`])), [session.id])

  // The draft card appears once its first line has revealed, then stays mounted (busy) while
  // later lines reveal, so focus on "Try another angle" isn't thrown away.
  const [cardLive, setCardLive] = useState(false)
  if (!session.proposal && cardLive) setCardLive(false)
  if (session.proposal && pending.length === 0 && !cardLive) setCardLive(true)
  const showCard = !!session.proposal && (cardLive || pending.length === 0)

  // Keep the newest line in view as the transcript grows.
  useEffect(() => {
    const scroller = scrollRef.current
    const list = listRef.current
    if (!scroller || !list) return
    const ro = new ResizeObserver(() => scroller.scrollTo({ top: scroller.scrollHeight }))
    ro.observe(list)
    return () => ro.disconnect()
  }, [])

  // The coach's latest turn, for screen readers: everything before the question (or the whole
  // turn when there is no question) is read with whatever focus lands on next.
  const turn = session.transcript.slice(turnStart).filter((m) => m.role === 'coach')
  const context = (session.prompt ? turn.slice(0, -1) : turn).map((m) => m.text).join(' ')
  const contextId = context ? `${idBase}-context` : null

  // When a turn settles: move focus to the new controls if focus was lost with the old ones;
  // otherwise speak the turn once. Never both, so nothing cuts the other off.
  const turnKey = turn.map(keyOf).join()
  const spoken = useRef<string | null>(null)
  useEffect(() => {
    if (!open || !settled) return
    const d = dialogRef.current
    const active = document.activeElement
    const lost = !active || active === document.body || active === d || !d?.contains(active)
    const target = session.prompt
      ? firstOptionRef.current
      : session.proposal
        ? draftHeadingRef.current
        : session.step === 'reflectDone'
          ? idleRef.current
          : null
    if (!turnKey) {
      // Nothing new to read (e.g. the server didn't take a typed answer), but the controls
      // that had focus may have gone while the coach was thinking: put focus back.
      if (target && (wantFocus.current || lost)) {
        wantFocus.current = false
        target.focus()
      }
      return
    }
    const fresh = spoken.current !== turnKey
    if (!fresh && !wantFocus.current) return
    spoken.current = turnKey
    if (target && (wantFocus.current || lost)) {
      wantFocus.current = false
      target.focus()
    } else if (fresh) {
      setAnnouncement(turn.map((m) => m.text).join(' '))
    }
  }, [open, settled, turnKey, turn, session.prompt, session.proposal, session.step])

  const handleCancel = (e: SyntheticEvent<HTMLDialogElement>) => {
    e.preventDefault() // React owns open state
    onClose()
  }

  const reflecting = session.mode === 'reflect'
  const progress = progressFor(session.mode, session.step)
  const questionId = `${idBase}-question`
  const idle = thinking
    ? 'The coach is writing…'
    : session.step === 'reflectDone'
      ? 'Nothing was changed. You can close this, or pick a next step after all.'
      : session.proposal
        ? reflecting
          ? 'Use the next step, or try a different one.'
          : 'Use the draft, or try another angle.'
        : ''
  const promptKey = session.prompt ? `${session.step}:${session.prompt.question}` : null

  return (
    <dialog
      ref={dialogRef}
      className="coach-dialog"
      aria-labelledby={`${idBase}-title`}
      aria-describedby={`${idBase}-desc`}
      onCancel={handleCancel}
      // Close on the backdrop only when the press started there too, so a text selection
      // dragged out of the dialog doesn't close it.
      onMouseDown={(e) => {
        pressedOnBackdrop.current = e.target === dialogRef.current
      }}
      onClick={(e) => {
        if (pressedOnBackdrop.current && e.target === dialogRef.current) onClose()
        pressedOnBackdrop.current = false
      }}
    >
      <div className="coach-shell">
        <header className="coach-head">
          <img src="/img/alaska-tail.svg" alt="" className="coach-avatar" width="22" height="28" />
          <div className="coach-head-text">
            <h2 id={`${idBase}-title`} className="coach-title">
              {reflecting ? REFLECT_TITLE : 'Goal coach'}
            </h2>
            <p id={`${idBase}-desc`} className="coach-badge">
              {session.coach === 'live' ? 'AI coach (Claude) · demo · suggestions only' : 'Scripted demo · no AI model'}
            </p>
          </div>
          <button type="button" className="icon-button coach-close" aria-label="Close coach" onClick={onClose}>
            <Icon icon={xIcon} />
          </button>
        </header>

        <ol className="coach-progress" aria-label="Progress">
          {progress.steps.map((p, i) => (
            <li
              key={p.step}
              className={i < progress.index ? 'is-done' : i === progress.index ? 'is-current' : ''}
              aria-current={i === progress.index ? 'step' : undefined}
            >
              <span className="progress-dot" aria-hidden="true" />
              <span className="progress-label">{p.label}</span>
            </li>
          ))}
        </ol>

        <div className="coach-transcript" ref={scrollRef}>
          <ol className="msg-list" ref={listRef} aria-label="Conversation">
            {session.transcript.map((m) => {
              const isPending = m.role === 'coach' && !revealed.has(keyOf(m))
              if (isPending && m.id !== animatingId) return null
              return <ChatMessage key={keyOf(m)} message={m} animate={m.id === animatingId} onRevealed={onRevealed} />
            })}
            {thinking && echo && (
              <li className="msg msg-user">
                <p className="msg-bubble">
                  <span className="sr-only">You: </span>
                  {echo}
                </p>
              </li>
            )}
            {thinking && <TypingIndicator />}
          </ol>

          {showCard && session.proposal && (
            <DraftCard
              proposal={session.proposal}
              busy={thinking || pending.length > 0}
              headingRef={draftHeadingRef}
              describedBy={contextId}
              applyHint={applyHint}
              canUse={canUse}
              onUse={() => session.proposal && onUse(session.proposal)}
              onRegenerate={() => act({ type: 'regenerate' })}
              onRevise={() => act({ type: 'revise' })}
              onRestart={() => act({ type: 'restart' })}
              idBase={`${idBase}-draft`}
              reviseLabel={reflecting ? 'Pick another next step' : undefined}
            />
          )}
        </div>

        <div className="coach-composer">
          {contextId && (
            <p id={contextId} className="sr-only">
              {context}
            </p>
          )}
          {settled && session.prompt ? (
            <>
              <p id={questionId} className="sr-only">
                {session.prompt.question}
              </p>
              <QuickReplies
                key={promptKey}
                prompt={session.prompt}
                questionId={questionId}
                contextId={contextId}
                firstRef={firstOptionRef}
                onChoose={(id, label) => act({ type: 'choose', optionId: id }, label)}
                onChooseMany={(ids, labels) => act({ type: 'chooseMany', optionIds: ids }, labels.join(' · '))}
                onText={(text) => act({ type: 'text', text }, text.trim())}
              />
            </>
          ) : (
            // After "Keep it as it is" nothing is left to choose: focus lands here and reads the turn.
            <p
              ref={idleRef}
              className="composer-idle"
              tabIndex={session.step === 'reflectDone' ? -1 : undefined}
              aria-describedby={session.step === 'reflectDone' && contextId ? contextId : undefined}
            >
              {idle}
            </p>
          )}
          {settled && !thinking && session.step === 'reflectDone' && (
            // "Keep it as it is" isn't a dead end: the person can still pick a next step or start over.
            <div className="draft-secondary">
              <button type="button" className="btn btn-ghost btn-sm" onClick={() => act({ type: 'revise' })}>
                <Icon icon={arrowLeftIcon} /> Pick a next step
              </button>
              <button type="button" className="btn btn-ghost btn-sm" onClick={() => act({ type: 'restart' })}>
                <Icon icon={restartIcon} /> Start over
              </button>
            </div>
          )}
          {notice && !thinking && (
            <p className="composer-notice" role="status">
              {notice}
            </p>
          )}
          {error && !thinking && (
            <p className="composer-error" role="alert">
              {error}{' '}
              {session.step === 'intro' && (
                <button type="button" className="btn btn-ghost btn-sm" onClick={() => act({ type: 'start' })}>
                  Try again
                </button>
              )}
            </p>
          )}
        </div>
      </div>
      <p className="sr-only" aria-live="polite">
        {announcement}
      </p>
    </dialog>
  )
}
