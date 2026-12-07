// Browser preferences only (which demo person, which patterns are hidden). Goal
// drafts live on the server.

export const prefKeys = {
  persona: 'goal-coach:v1:persona',
  /** Patterns the person said aren't the same goal: goal refs only, never free text. */
  patternsDismissed: (personaId: string) => `goal-coach:v1:patterns-dismissed:${personaId}`,
} as const

export const PATTERNS_DISMISSED_PREFIX = 'goal-coach:v1:patterns-dismissed:'
