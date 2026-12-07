import xIcon from '@alaskaairux/icons/dist/icons/interface/x-lg.mjs'
import { Icon } from './Icon'
import { useEffect, useRef, type RefObject } from 'react'
import type { FiledGoal } from '../api/types.ts'
import type { GoalDraft } from '../lib/goal-form.ts'
import { FiledGoalFields } from './FiledGoalFields.tsx'
import { GoalEditor, type Notice } from './GoalEditor.tsx'
import { RevisionCompare } from './RevisionCompare.tsx'

interface Props {
  filed: FiledGoal
  index: number
  revision: GoalDraft
  dirty: boolean
  saving: boolean
  notice: Notice | null
  descriptionRef: RefObject<HTMLTextAreaElement | null>
  onChange: (patch: Partial<GoalDraft>) => void
  onSave: () => void
  onCoach: (trigger: HTMLButtonElement) => void
  onDiscard: () => void
  onClose: () => void
}

/** The submitted goal beside the person's revision, and what changed. The submitted goal never changes. */
export function RevisionEditor({ filed, index, revision, onClose, ...editor }: Props) {
  const headingRef = useRef<HTMLHeadingElement>(null)
  const base = `rev-${filed.ref}`

  // Opening moves focus to the heading, so the two columns are read in order. Not when it mounts
  // because someone switched person in the header: that would pull focus out of the switcher.
  useEffect(() => {
    if (!document.activeElement?.closest('.site-header')) headingRef.current?.focus()
  }, [])

  return (
    <section className="revision-editor" aria-labelledby={`${base}-title`}>
      <header className="revision-head">
        <h3 id={`${base}-title`} ref={headingRef} tabIndex={-1} className="editor-title">
          Revising submitted goal {index + 1}
        </h3>
        <span className="chip chip-warn">Revision · not in Career Runway</span>
        <button type="button" className="btn btn-ghost btn-sm revision-close" onClick={onClose}>
          <Icon icon={xIcon} /> Close
          <span className="sr-only"> revision of submitted goal {index + 1}</span>
        </button>
      </header>
      <div className="revision-columns">
        <section className="revision-filed" aria-labelledby={`${base}-now`}>
          <h4 id={`${base}-now`} className="compare-title">
            In Career Runway now · mock data
          </h4>
          <FiledGoalFields goal={filed} />
        </section>
        <GoalEditor
          goal={revision}
          index={index}
          revisionOf={filed}
          dirty={editor.dirty}
          saving={editor.saving}
          notice={editor.notice}
          descriptionRef={editor.descriptionRef}
          onChange={editor.onChange}
          onSave={editor.onSave}
          onCoach={editor.onCoach}
          onRemove={editor.onDiscard}
        />
      </div>
      <RevisionCompare filed={filed} revision={revision} headingId={`${base}-changes`} />
    </section>
  )
}
