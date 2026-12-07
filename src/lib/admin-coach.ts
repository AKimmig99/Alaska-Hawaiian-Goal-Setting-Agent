// The goal coach controls (the admin view of the kill switch, backend/app/api/admin.py). DOM-free: copy and rules.
// The server is the authority: it checks the admin group, refuses "live" when the AI coach isn't configured and
// refuses any change while an operator has the whole app in maintenance. These rules only shape the page.

import type { AdminCoachMode, CoachServingMode, SwitchMode } from '../api/types.ts'

export const ADMIN_TITLE = 'Goal coach controls'
export const ADMIN_LEDE = 'Turn the goal coach on or off for everyone. No deploy or restart is needed.'

/** What a server is serving, in a few words. */
export const SERVING_TEXT: Record<SwitchMode, string> = {
  live: 'AI coach on',
  scripted: 'Scripted coach on (no AI)',
  coach_off: 'Coach turned off',
  off: 'Maintenance (operator)',
}

export interface CoachChoice {
  mode: CoachServingMode
  label: string
  hint: string
}

export const CHOICES: readonly CoachChoice[] = [
  {
    mode: 'live',
    label: 'On – AI coach (Claude)',
    hint: 'The coach uses the AI model. It suggests; nothing applies until the person accepts it.',
  },
  { mode: 'scripted', label: 'On – scripted coach, no AI model', hint: 'The coach follows its script. No model calls.' },
  {
    mode: 'coach_off',
    label: 'Off – nobody can use the coach; no model calls',
    hint: 'Goals, drafts and team views keep working.',
  },
]

export const LIVE_NOT_CONFIGURED = "Not available: this server isn't set up for the AI coach."
export const MAINTENANCE_NOTE =
  'An operator has put the whole app into maintenance. Only an operator can end it, from the command line.'
export const FOLLOW_NOTE =
  'This server changes at once; the others follow within 30 seconds. Every change is recorded in the audit log.'
export const CONFIRM_OFF_TITLE = 'Turn the goal coach off for everyone?'
export const CONFIRM_OFF_BODY =
  'Nobody will be able to use the coach and no AI model calls will be made until an admin turns it back on. Goals, drafts and team views keep working.'
export const NOTHING_TO_CHANGE = 'That is already the setting. Nothing changed.'

/** The status line: what this server serves, and the stored setting when the two differ (a change still spreading). */
export function statusText(state: AdminCoachMode): string {
  const serving = SERVING_TEXT[state.serving]
  return state.mode === state.serving ? serving : `${serving} on this server · set to: ${SERVING_TEXT[state.mode]}`
}

/** Why a choice can't be picked, or null. While maintenance is on the whole form is locked instead. */
export function choiceDisabledReason(choice: CoachServingMode, state: AdminCoachMode): string | null {
  return choice === 'live' && !state.liveConfigured ? LIVE_NOT_CONFIGURED : null
}

/** Turning the coach off for everyone asks first; turning it on, or switching AI and scripted, does not. */
export const needsConfirm = (from: SwitchMode, to: CoachServingMode): boolean => to === 'coach_off' && from !== 'coach_off'

/** The choice the form starts on: the current setting, or none while maintenance is on. */
export const initialChoice = (state: AdminCoachMode): CoachServingMode | null => (state.mode === 'off' ? null : state.mode)

export const savedText = (state: AdminCoachMode): string => `Saved: ${SERVING_TEXT[state.serving]}. ${FOLLOW_NOTE}`

/** "Last changed Dec 4, 2026, 3:15 PM", or null when the switch was never set (the startup default). */
export function lastChangedText(iso: string | null): string | null {
  if (!iso) return null
  const when = new Date(iso)
  if (Number.isNaN(when.getTime())) return null
  return `Last changed ${when.toLocaleString('en-US', { month: 'short', day: 'numeric', year: 'numeric', hour: 'numeric', minute: '2-digit' })}`
}
