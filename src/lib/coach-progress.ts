// The visible stages of a coach conversation, for the progress indicator. DOM-free.

import type { CoachMode, CoachStep } from '../api/types.ts'

export const PROGRESS_STEPS = [
  { step: 'workType', label: 'Your work' },
  { step: 'focus', label: 'Focus' },
  { step: 'focusDetail', label: 'Detail' },
  { step: 'measure', label: 'Measure' },
  { step: 'draft', label: 'Draft' },
] as const

export const REFLECT_PROGRESS_STEPS = [
  { step: 'reflectProgress', label: 'How it went' },
  { step: 'reflectNext', label: 'Next step' },
  { step: 'draft', label: 'Draft' },
] as const

export function progressIndex(step: CoachStep): number {
  switch (step) {
    case 'intro':
    case 'workType':
    case 'workDetail':
    case 'reflectProgress':
    case 'reflectFollowUp':
      return 0
    case 'focus':
    case 'reflectNext':
    case 'reflectDone':
      return 1
    case 'focusDetail':
      return 2
    case 'measure':
      return 3
    case 'draft':
      return 4
  }
}

function reflectIndex(step: CoachStep): number {
  switch (step) {
    case 'reflectNext':
    case 'reflectDone':
      return 1
    case 'draft':
      return 2
    default:
      return 0
  }
}

/** The stages to show for a conversation and where it is now. */
export function progressFor(mode: CoachMode, step: CoachStep): { steps: readonly { step: string; label: string }[]; index: number } {
  return mode === 'reflect'
    ? { steps: REFLECT_PROGRESS_STEPS, index: reflectIndex(step) }
    : { steps: PROGRESS_STEPS, index: progressIndex(step) }
}
