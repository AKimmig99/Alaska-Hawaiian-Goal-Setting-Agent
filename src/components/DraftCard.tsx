import arrowLeftIcon from '@alaskaairux/icons/dist/icons/interface/arrow-left.mjs'
import checkIcon from '@alaskaairux/icons/dist/icons/interface/checkmark-lg.mjs'
import restartIcon from '@alaskaairux/icons/dist/icons/terminal/round-trip-arrows.mjs'
import shuffleIcon from '@alaskaairux/icons/dist/icons/terminal/round-trip-arrows-horizontal.mjs'
import { Icon } from './Icon'
import type { RefObject } from 'react'
import { CATEGORIES } from '../data/career-runway.ts'
import type { DraftProposal } from '../api/types.ts'
import { formatDate } from '../lib/format.ts'
import { checkLimit } from '../lib/goal-form.ts'

interface Props {
  proposal: DraftProposal
  busy: boolean
  headingRef: RefObject<HTMLHeadingElement | null>
  /** The coach's words for this turn, read when focus lands on the heading. */
  describedBy: string | null
  applyHint: string
  /** False when there is no empty goal to fill and no room for another. */
  canUse: boolean
  onUse: () => void
  onRegenerate: () => void
  onRevise: () => void
  onRestart: () => void
  /** Keeps ids unique when two coach dialogs share the page. */
  idBase?: string
  /** "Change my answers" by default; the reflection says "Pick another next step". */
  reviseLabel?: string
}

export function DraftCard({
  proposal,
  busy,
  headingRef,
  describedBy,
  applyHint,
  canUse,
  onUse,
  onRegenerate,
  onRevise,
  onRestart,
  idBase = 'draft',
  reviseLabel = 'Change my answers',
}: Props) {
  const hint = CATEGORIES.find((c) => c.value === proposal.category)?.hint
  const desc = checkLimit(proposal.description, 'description')
  const measure = checkLimit(proposal.measure, 'measure')
  const present = proposal.smart.filter((o) => o.status === 'present')
  const absent = proposal.smart.filter((o) => o.status !== 'present')

  return (
    <section className={`draft-card${busy ? ' is-busy' : ''}`} aria-labelledby={`${idBase}-heading`} aria-busy={busy}>
      <header className="draft-head">
        <h3
          id={`${idBase}-heading`}
          ref={headingRef}
          tabIndex={-1}
          className="draft-label"
          aria-describedby={describedBy ?? undefined}
        >
          {proposal.generatedBy === 'claude_live' ? 'AI-generated draft (Claude, demo)' : 'Scripted draft (demo)'}
        </h3>
        {proposal.variantCount > 1 && (
          <span className="draft-angle">
            Angle {proposal.variant + 1} of {proposal.variantCount}
          </span>
        )}
      </header>

      <dl className="draft-fields">
        <div className="draft-field">
          <dt>
            Goal Description <span className="draft-count">{desc.count} / {desc.max}</span>
          </dt>
          <dd className="draft-prose">{proposal.description}</dd>
        </div>
        <div className="draft-field">
          <dt>Category</dt>
          <dd>
            <span className="chip chip-tint">{proposal.category}</span>
            {hint && <span className="draft-hint">{hint}</span>}
          </dd>
        </div>
        <div className="draft-field">
          <dt>
            Measure of Success <span className="draft-count">{measure.count} / {measure.max}</span>
          </dt>
          <dd className="draft-prose">{proposal.measure}</dd>
        </div>
        <div className="draft-field draft-pair">
          <dt>Start Date</dt>
          <dd>{formatDate(proposal.startDate)}</dd>
        </div>
        <div className="draft-field draft-pair">
          <dt>Due Date</dt>
          <dd>{formatDate(proposal.dueDate)}</dd>
        </div>
        <div className="draft-field draft-pair">
          <dt>Status</dt>
          <dd>{proposal.status}</dd>
        </div>
        <div className="draft-field">
          <dt>Initiatives</dt>
          <dd className="chip-row">
            {proposal.initiatives.map((i) => (
              <span key={i} className="chip">
                {i}
              </span>
            ))}
          </dd>
        </div>
      </dl>

      <details className="draft-why">
        <summary>Why this draft</summary>
        <div className="why-body">
          {proposal.sizingNote && <p>{proposal.sizingNote}</p>}
          {present.length > 0 && (
            <>
              <p className="why-sub">What Alaska's SMART guide looks for, and where this draft has it</p>
              <ul>
                {present.map((o) => (
                  <li key={o.letter}>
                    <strong>{o.name}</strong>: {o.definition}.
                  </li>
                ))}
              </ul>
            </>
          )}
          {absent.length > 0 && (
            <p>
              Less visible here: {absent.map((o) => o.name).join(', ')}. Alaska's guide notes not every goal needs all
              five.
            </p>
          )}
          <p className="why-sub">Drawn from</p>
          <ul className="provenance">
            {proposal.provenance.map((p) => (
              <li key={p}>{p}</li>
            ))}
          </ul>
        </div>
      </details>

      <footer className="draft-actions">
        <div className="draft-primary">
          <button
            type="button"
            className="btn btn-primary"
            onClick={() => canUse && !busy && onUse()}
            aria-disabled={!canUse || busy || undefined}
            aria-describedby={`${idBase}-apply-hint`}
          >
            <Icon icon={checkIcon} /> Use this draft
          </button>
          <p id={`${idBase}-apply-hint`} className="draft-apply-hint">
            {applyHint}
          </p>
        </div>
        {/* aria-disabled, not disabled, while busy: focus stays on the button just pressed. */}
        <div className="draft-secondary">
          <button type="button" className="btn btn-ghost btn-sm" onClick={() => !busy && onRegenerate()} aria-disabled={busy || undefined}>
            <Icon icon={shuffleIcon} /> Try another angle
          </button>
          <button type="button" className="btn btn-ghost btn-sm" onClick={() => !busy && onRevise()} aria-disabled={busy || undefined}>
            <Icon icon={arrowLeftIcon} /> {reviseLabel}
          </button>
          <button type="button" className="btn btn-ghost btn-sm" onClick={() => !busy && onRestart()} aria-disabled={busy || undefined}>
            <Icon icon={restartIcon} /> Start over
          </button>
        </div>
      </footer>
    </section>
  )
}
