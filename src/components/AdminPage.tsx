import { useEffect, useRef, useState, type FormEvent } from 'react'
import { api } from '../api/client.ts'
import type { AdminCoachMode, CoachServingMode, SwitchMode } from '../api/types.ts'
import { useApiResource } from '../hooks/useApiResource.ts'
import {
  ADMIN_LEDE,
  ADMIN_TITLE,
  CHOICES,
  CONFIRM_OFF_BODY,
  CONFIRM_OFF_TITLE,
  FOLLOW_NOTE,
  MAINTENANCE_NOTE,
  NOTHING_TO_CHANGE,
  choiceDisabledReason,
  initialChoice,
  lastChangedText,
  needsConfirm,
  savedText,
  statusText,
} from '../lib/admin-coach.ts'

interface Props {
  /** Told what this server serves, on load and after each change, so the rest of the page follows at once. */
  onServing: (serving: SwitchMode) => void
}

/**
 * The goal coach controls: the kill switch for an admin. Only reachable from the Admin tab, which only admins see;
 * the server refuses the admin API to anyone else (403) and audits every change.
 */
export function AdminPage({ onServing }: Props) {
  const { state, retry } = useApiResource('admin:/coach-mode', () => api.adminCoachMode())
  const [latest, setLatest] = useState<AdminCoachMode | null>(null)
  const [selected, setSelected] = useState<CoachServingMode | null>(null)
  const [confirming, setConfirming] = useState(false)
  const [busy, setBusy] = useState(false)
  const [result, setResult] = useState('')
  const [error, setError] = useState<string | null>(null)
  const applyRef = useRef<HTMLButtonElement>(null)
  const confirmRef = useRef<HTMLButtonElement>(null)

  const current = latest ?? (state.status === 'ready' ? state.data : null)
  const serving = current?.serving
  useEffect(() => {
    if (serving) onServing(serving)
  }, [serving, onServing])

  useEffect(() => {
    if (confirming) confirmRef.current?.focus()
  }, [confirming])

  const save = async (mode: CoachServingMode) => {
    setBusy(true)
    setConfirming(false)
    setError(null)
    setResult('')
    try {
      const next = await api.setAdminCoachMode(mode)
      setLatest(next)
      setSelected(null)
      setResult(savedText(next))
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Something went wrong. Try again.')
    } finally {
      setBusy(false)
      requestAnimationFrame(() => applyRef.current?.focus())
    }
  }

  const head = (
    <div className="page-head">
      <p className="eyebrow">Admin</p>
      <h1 className="page-title" tabIndex={-1}>
        {ADMIN_TITLE}
      </h1>
      <p className="page-sub">{ADMIN_LEDE}</p>
    </div>
  )

  if (!current) {
    return (
      <>
        {head}
        {state.status === 'error' ? (
          <div className="status-panel" role="alert">
            <h2 className="section-title">Couldn't load the goal coach controls</h2>
            <p>{state.message}</p>
            <button type="button" className="btn btn-secondary" onClick={retry}>
              Try again
            </button>
          </div>
        ) : (
          <p className="status-line" role="status">
            Loading the goal coach controls…
          </p>
        )}
      </>
    )
  }

  const locked = current.mode === 'off'
  const choice = selected ?? initialChoice(current)
  const changed = lastChangedText(current.updatedAt)

  const submit = (e: FormEvent) => {
    e.preventDefault()
    if (locked || busy || choice === null) return
    setError(null)
    if (choice === current.mode) {
      setResult(NOTHING_TO_CHANGE)
      return
    }
    if (needsConfirm(current.mode, choice)) {
      setResult('')
      setConfirming(true)
      return
    }
    void save(choice)
  }

  const cancel = () => {
    setConfirming(false)
    applyRef.current?.focus()
  }

  return (
    <>
      {head}
      <section className="panel admin-panel" aria-labelledby="admin-status-title">
        <h2 id="admin-status-title" className="panel-title">
          Now serving
        </h2>
        <p className="admin-status">
          <span className={`chip ${current.serving === 'live' || current.serving === 'scripted' ? 'chip-tint' : 'chip-warn'}`}>
            {statusText(current)}
          </span>
        </p>
        {changed && <p className="field-hint">{changed}</p>}
        {locked && (
          <p className="admin-locked" role="note">
            {MAINTENANCE_NOTE}
          </p>
        )}

        <form className="admin-form" onSubmit={submit}>
          <fieldset className="field" disabled={locked || busy}>
            <legend className="field-label">Goal coach</legend>
            <div className="choice-cards admin-choices">
              {CHOICES.map((c) => {
                const reason = choiceDisabledReason(c.mode, current)
                const hintId = `admin-choice-${c.mode}-hint`
                return (
                  <label key={c.mode} className="choice-card">
                    <input
                      type="radio"
                      name="coach-mode"
                      value={c.mode}
                      checked={choice === c.mode}
                      disabled={reason !== null}
                      aria-describedby={hintId}
                      onChange={() => {
                        setSelected(c.mode)
                        setConfirming(false)
                        setResult('')
                      }}
                    />
                    <span className="choice-body">
                      <span className="choice-title">{c.label}</span>
                      <span id={hintId} className="choice-hint">
                        {reason ?? c.hint}
                      </span>
                    </span>
                  </label>
                )
              })}
            </div>
          </fieldset>

          {confirming ? (
            <div className="admin-confirm" role="group" aria-labelledby="admin-confirm-title" aria-describedby="admin-confirm-body">
              <h3 id="admin-confirm-title" className="admin-confirm-title">
                {CONFIRM_OFF_TITLE}
              </h3>
              <p id="admin-confirm-body">{CONFIRM_OFF_BODY}</p>
              <div className="admin-actions">
                <button ref={confirmRef} type="button" className="btn btn-primary" onClick={() => void save('coach_off')}>
                  Turn the coach off
                </button>
                <button type="button" className="btn btn-secondary" onClick={cancel}>
                  Cancel
                </button>
              </div>
            </div>
          ) : (
            <div className="admin-actions">
              <button ref={applyRef} type="submit" className="btn btn-primary" disabled={locked || busy}>
                {busy ? 'Saving…' : 'Apply'}
              </button>
            </div>
          )}
        </form>

        <p className="field-hint">{FOLLOW_NOTE}</p>
        <p className="admin-result" role="status">
          {result}
        </p>
        {error && (
          <p className="admin-error tone-danger" role="alert">
            {error}
          </p>
        )}
      </section>
    </>
  )
}
