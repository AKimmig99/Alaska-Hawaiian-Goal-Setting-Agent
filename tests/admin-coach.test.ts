import { test } from 'node:test'
import assert from 'node:assert/strict'
import type { AdminCoachMode } from '../src/api/types.ts'
import {
  CHOICES,
  LIVE_NOT_CONFIGURED,
  SERVING_TEXT,
  choiceDisabledReason,
  initialChoice,
  lastChangedText,
  needsConfirm,
  savedText,
  statusText,
} from '../src/lib/admin-coach.ts'
import { COACH_OFF_NOTE, coachAvailable } from '../src/lib/coach-availability.ts'

const state = (over: Partial<AdminCoachMode> = {}): AdminCoachMode => ({
  mode: 'scripted',
  serving: 'scripted',
  liveConfigured: true,
  updatedAt: null,
  ...over,
})

test('the admin can choose AI, scripted or off, never operator maintenance', () => {
  assert.deepEqual(
    CHOICES.map((c) => c.mode),
    ['live', 'scripted', 'coach_off'],
  )
  assert.match(CHOICES[2].label, /no model calls/)
})

test('the AI choice is unavailable, with a reason, when the server is not set up for it', () => {
  assert.equal(choiceDisabledReason('live', state({ liveConfigured: false })), LIVE_NOT_CONFIGURED)
  assert.equal(choiceDisabledReason('live', state()), null)
  for (const mode of ['scripted', 'coach_off'] as const) assert.equal(choiceDisabledReason(mode, state({ liveConfigured: false })), null)
})

test('only turning the coach off asks for confirmation', () => {
  assert.equal(needsConfirm('live', 'coach_off'), true)
  assert.equal(needsConfirm('scripted', 'coach_off'), true)
  assert.equal(needsConfirm('coach_off', 'coach_off'), false)
  assert.equal(needsConfirm('coach_off', 'live'), false)
  assert.equal(needsConfirm('live', 'scripted'), false)
})

test('the form starts on the current setting, and on nothing during maintenance', () => {
  assert.equal(initialChoice(state({ mode: 'coach_off' })), 'coach_off')
  assert.equal(initialChoice(state({ mode: 'off', serving: 'off' })), null)
})

test('the status says what this server serves, and the setting while a change is still spreading', () => {
  assert.equal(statusText(state({ mode: 'live', serving: 'live' })), 'AI coach on')
  assert.equal(statusText(state({ mode: 'coach_off', serving: 'scripted' })), 'Scripted coach on (no AI) on this server · set to: Coach turned off')
  for (const text of Object.values(SERVING_TEXT)) assert.ok(text.length > 0)
  assert.match(savedText(state({ mode: 'coach_off', serving: 'coach_off' })), /^Saved: Coach turned off\. .*30 seconds.*audit log/)
})

test('last changed is shown only for a real timestamp', () => {
  assert.equal(lastChangedText(null), null)
  assert.equal(lastChangedText('not a date'), null)
  assert.match(lastChangedText('2026-12-04T15:15:00Z') ?? '', /^Last changed Dec 4, 2026/)
})

test('the coach is available unless an admin turned it off', () => {
  assert.equal(coachAvailable('live'), true)
  assert.equal(coachAvailable('scripted'), true)
  assert.equal(coachAvailable('coach_off'), false)
  assert.match(COACH_OFF_NOTE, /turned off/)
})

test('no copy says a goal was filed, synced or sent', () => {
  const copy = [...CHOICES.flatMap((c) => [c.label, c.hint]), ...Object.values(SERVING_TEXT), LIVE_NOT_CONFIGURED, COACH_OFF_NOTE]
  for (const text of copy) assert.doesNotMatch(text, /\b(filed|synced|sent)\b/i)
})
