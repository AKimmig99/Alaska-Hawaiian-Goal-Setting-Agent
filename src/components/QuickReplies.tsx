import arrowRightIcon from '@alaskaairux/icons/dist/icons/interface/arrow-right.mjs'
import checkIcon from '@alaskaairux/icons/dist/icons/interface/checkmark-lg.mjs'
import { Icon } from './Icon'
import { useState, type RefObject } from 'react'
import type { CoachPrompt } from '../api/types.ts'

interface Props {
  prompt: CoachPrompt
  questionId: string
  /** Earlier coach lines in this turn, read before the question when focus lands here. */
  contextId: string | null
  firstRef: RefObject<HTMLElement | null>
  onChoose: (id: string, label: string) => void
  onChooseMany: (ids: string[], labels: string[]) => void
  onText: (text: string) => void
}

export function QuickReplies({ prompt, questionId, contextId, firstRef, onChoose, onChooseMany, onText }: Props) {
  const [selected, setSelected] = useState<string[]>([])
  const labelledBy = contextId ? `${contextId} ${questionId}` : questionId
  const [text, setText] = useState('')
  const max = prompt.max ?? 1
  const textMax = prompt.textMax ?? 90
  // Counted the way the server counts: trimmed, by character (not UTF-16 unit).
  const used = [...text.trim()].length
  const over = used - textMax
  // Punctuation alone isn't an answer; over-long text is never cut, only blocked with a reason.
  const sendable = text.replace(/[\s.,;:!?]+/g, '') !== '' && over <= 0
  const setFirst = (el: HTMLElement | null, i: number) => {
    if (i === 0) firstRef.current = el
  }

  return (
    <div className="quick-replies">
      {prompt.kind === 'cards' && (
        <div className="focus-cards" role="group" aria-labelledby={labelledBy}>
          {prompt.options.map((o, i) => (
            <button
              key={o.id}
              ref={(el) => setFirst(el, i)}
              type="button"
              className={`focus-card${o.tag ? ' is-suggested' : ''}`}
              onClick={() => onChoose(o.id, o.label)}
            >
              {o.tag && <span className="focus-tag">{o.tag}</span>}
              <span className="focus-title">{o.label}</span>
              {o.description && <span className="focus-desc">{o.description}</span>}
            </button>
          ))}
        </div>
      )}

      {prompt.kind === 'single' && (
        <div className="reply-chips" role="group" aria-labelledby={labelledBy}>
          {prompt.options.map((o, i) => (
            <button
              key={o.id}
              ref={(el) => setFirst(el, i)}
              type="button"
              className={`reply-chip${o.description ? ' has-desc' : ''}`}
              onClick={() => onChoose(o.id, o.label)}
            >
              <span className="reply-label">{o.label}</span>
              {o.description && <span className="reply-desc">{o.description}</span>}
            </button>
          ))}
        </div>
      )}

      {prompt.kind === 'multi' && (
        <div className="multi">
          <div className="reply-chips" role="group" aria-labelledby={labelledBy}>
            {prompt.options.map((o, i) => {
              const on = selected.includes(o.id)
              const full = !on && selected.length >= max
              return (
                <button
                  key={o.id}
                  ref={(el) => setFirst(el, i)}
                  type="button"
                  className="reply-chip toggle"
                  aria-pressed={on}
                  aria-disabled={full || undefined}
                  onClick={() => {
                    if (full) return
                    setSelected(on ? selected.filter((x) => x !== o.id) : [...selected, o.id])
                  }}
                >
                  <Icon icon={checkIcon} className="toggle-check" />
                  <span className="reply-label">{o.label}</span>
                </button>
              )
            })}
          </div>
          <div className="multi-foot">
            <span className="multi-count" aria-live="polite">
              {selected.length} of {max} picked
            </span>
            <button
              type="button"
              className="btn btn-primary btn-sm"
              disabled={selected.length === 0}
              onClick={() => {
                const picked = prompt.options.filter((o) => selected.includes(o.id))
                onChooseMany(
                  picked.map((o) => o.id),
                  picked.map((o) => o.label),
                )
              }}
            >
              Continue <Icon icon={arrowRightIcon} />
            </button>
          </div>
        </div>
      )}

      {prompt.allowText && (
        <form
          className="composer"
          onSubmit={(e) => {
            e.preventDefault()
            if (!sendable) return
            onText(text)
          }}
        >
          <label className="sr-only" htmlFor={`${questionId}-text`}>
            {prompt.textPlaceholder}
          </label>
          <input
            id={`${questionId}-text`}
            className="field-input composer-input"
            placeholder={prompt.textPlaceholder}
            value={text}
            autoComplete="off"
            aria-invalid={over > 0 || undefined}
            aria-describedby={`${questionId}-text-count${over > 0 ? ` ${questionId}-text-reason` : ''}`}
            onChange={(e) => setText(e.target.value)}
          />
          <span
            id={`${questionId}-text-count`}
            className={`composer-count${over > 0 ? ' is-over' : used >= textMax ? ' is-full' : ''}`}
          >
            <span className="sr-only">Characters used: </span>
            {used} / {textMax}
            {over <= 0 && used >= textMax && ' · at the limit'}
          </span>
          <button type="submit" className="icon-button composer-send" aria-label="Send" disabled={!sendable}>
            <Icon icon={arrowRightIcon} />
          </button>
          {over > 0 && (
            <p id={`${questionId}-text-reason`} className="composer-reason">
              Shorten your answer by {over} character{over === 1 ? '' : 's'}. The coach takes up to {textMax}.
            </p>
          )}
        </form>
      )}
    </div>
  )
}
