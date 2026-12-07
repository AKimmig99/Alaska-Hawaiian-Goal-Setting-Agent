// Verbatim from fixtures/career-runway-template.json (Career Runway "Create Performance Goal" form,
// confirmed 2026-10-28). Do not paraphrase labels: they are picklists with stable IDs.

export const CATEGORIES = [
  { value: 'Business / Strategic Priorities', hint: 'divisional/strategic outcomes' },
  { value: 'Values & Leadership Principles', hint: 'develop and/or strengthen your how' },
  { value: 'Skills Development', hint: 'actions to build effectiveness in your role' },
] as const

export type Category = (typeof CATEGORIES)[number]['value']

export const STATUSES = ['Not Started', 'On Track', 'Completed', 'Deprioritized'] as const
export type Status = (typeof STATUSES)[number]

export const INITIATIVES = [
  'Invest in our People and Culture',
  'Generate Durable Financial Performance',
  'Deliver a Remarkable Travel Experience',
  'Be Best in Class Operators',
] as const
export type Initiative = (typeof INITIATIVES)[number]

export const FIELD_LIMITS = {
  description: 500,
  measure: 1000,
} as const

/** The goal plan year. One constant to flip. */
export const PLAN_YEAR = 2027

/** Career Runway's goal plan name, e.g. "2027 Delivering Outcomes". */
export function planName(year: number = PLAN_YEAR): string {
  return `${year} Delivering Outcomes`
}

/** Career Runway's entry deadline for the plan year's goals. */
export const ENTRY_DEADLINE = '28 February'
