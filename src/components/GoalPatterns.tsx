import chatIcon from '@alaskaairux/icons/dist/icons/interface/chat-stroke.mjs'
import { Icon } from './Icon'
import { useEffect, useRef, useState } from 'react'
import type { GoalPattern } from '../api/types.ts'
import type { GoalPatternsApi } from '../hooks/useGoalPatterns.ts'
import { useCoachAvailable } from '../hooks/useCoachAvailable.ts'
import { COACH_OFF_NOTE } from '../lib/coach-availability.ts'
import {
  DISMISSED_STATUS,
  PATTERNS_EMPTY,
  PATTERNS_ERROR,
  PATTERNS_HEADING,
  PATTERNS_LEDE,
  PATTERNS_PRIVACY,
  STRONG_NOTE,
  TALK_HINT,
  hiddenCountText,
  highlightParts,
  patternEyebrow,
  patternHeading,
  threadKey,
  whyLine,
} from '../lib/patterns.ts'

interface Props {
  patterns: GoalPatternsApi
  onTalk: (pattern: GoalPattern, trigger: HTMLButtonElement) => void
}

/**
 * Goals the person has come back to across periods, at the top of Past periods. Visible only to
 * them. Matched on wording, explained, and dismissable; "Talk it through" opens a short scripted
 * reflection.
 */
export function GoalPatterns({ patterns, onTalk }: Props) {
  const coachAvailable = useCoachAvailable()
  const [justHidden, setJustHidden] = useState<string | null>(null)
  const [focusTalk, setFocusTalk] = useState<string | null>(null)
  const undoRef = useRef<HTMLButtonElement>(null)
  const talkRefs = useRef(new Map<string, HTMLButtonElement>())

  useEffect(() => {
    if (justHidden) undoRef.current?.focus()
  }, [justHidden])

  useEffect(() => {
    if (!focusTalk) return
    talkRefs.current.get(focusTalk)?.focus()
    setFocusTalk(null)
  }, [focusTalk])

  if (patterns.status === 'loading') return null
  if (patterns.status === 'error') {
    return (
      <p className="patterns-error">
        {PATTERNS_ERROR}{' '}
        <button type="button" className="btn btn-ghost btn-sm" onClick={patterns.retry}>
          Try again
        </button>
      </p>
    )
  }

  const hide = (t: GoalPattern) => {
    patterns.dismiss(threadKey(t))
    setJustHidden(t.id)
  }
  const undo = () => {
    const id = justHidden
    patterns.undo()
    setJustHidden(null)
    if (id) setFocusTalk(id)
  }

  return (
    <section className="patterns" aria-labelledby="patterns-heading">
      <h3 id="patterns-heading" className="patterns-title">
        {PATTERNS_HEADING}
      </h3>
      <p className="patterns-lede">{PATTERNS_LEDE}</p>
      <p className="patterns-meta">{PATTERNS_PRIVACY}</p>

      {justHidden && (
        <p className="patterns-status" role="status">
          {DISMISSED_STATUS}{' '}
          <button ref={undoRef} type="button" className="btn btn-ghost btn-sm" onClick={undo}>
            Undo
          </button>
        </p>
      )}

      {patterns.threads.length === 0 ? (
        <div className="patterns-empty">
          <p>{PATTERNS_EMPTY}</p>
        </div>
      ) : (
        patterns.threads.map((t, i) => (
          <article key={t.id} className="pattern" aria-labelledby={`pattern-${t.id}`}>
            <p className="eyebrow">{patternEyebrow(t)}</p>
            <h4 id={`pattern-${t.id}`} className="pattern-title">
              {patternHeading(t)}
            </h4>
            <p className="pattern-why">{whyLine(t)}</p>
            {t.strength === 'strong' && <p className="pattern-note">{STRONG_NOTE}</p>}

            <ol className="pattern-timeline" aria-label="Goals in this pattern, oldest first">
              {t.goals.map((g) => (
                <li key={g.ref} className={g.current ? 'is-current' : undefined}>
                  <div className="pattern-year">
                    <span className="pattern-year-num">{g.planYear}</span>
                    {g.current && <span className="pattern-year-label">Submitted · mock data</span>}
                    <span className="chip">{g.status}</span>
                  </div>
                  <p className="pattern-text">
                    {highlightParts(g.description, g.highlights).map((part, j) =>
                      part.shared ? (
                        <mark key={j} className="pattern-word">
                          {part.text}
                        </mark>
                      ) : (
                        <span key={j}>{part.text}</span>
                      ),
                    )}
                  </p>
                </li>
              ))}
            </ol>

            <div className="pattern-actions">
              {coachAvailable && (
                <button
                  ref={(el) => {
                    if (el) talkRefs.current.set(t.id, el)
                    else talkRefs.current.delete(t.id)
                  }}
                  type="button"
                  className="btn btn-primary btn-sm"
                  aria-describedby={`pattern-${t.id}-hint`}
                  onClick={(e) => onTalk(t, e.currentTarget)}
                >
                  <Icon icon={chatIcon} /> Talk it through
                  <span className="sr-only"> (pattern {i + 1})</span>
                </button>
              )}
              <button type="button" className="btn btn-ghost btn-sm" onClick={() => hide(t)}>
                These aren't the same goal
              </button>
              <p id={`pattern-${t.id}-hint`} className="field-hint">
                {coachAvailable ? TALK_HINT : COACH_OFF_NOTE}
              </p>
            </div>
          </article>
        ))
      )}
      {patterns.hiddenCount > 0 && (
        <p className="patterns-hidden">
          {hiddenCountText(patterns.hiddenCount)}{' '}
          <button
            type="button"
            className="btn btn-ghost btn-sm"
            onClick={() => {
              patterns.restoreAll()
              setJustHidden(null)
            }}
          >
            Show hidden
          </button>
        </p>
      )}
    </section>
  )
}
