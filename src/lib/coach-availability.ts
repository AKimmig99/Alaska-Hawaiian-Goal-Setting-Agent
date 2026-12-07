// Whether the goal coach can be used right now (the kill switch, backend/app/killswitch.py). DOM-free.
// "coach_off": an admin turned the coach off for everyone. The server refuses every coach request (503) and makes no
// model call; hiding the buttons here only spares people a request that would be refused.

import type { CoachServingMode } from '../api/types.ts'

export const COACH_OFF_NOTE = 'The goal coach is turned off right now.'

export const coachAvailable = (mode: CoachServingMode): boolean => mode !== 'coach_off'
