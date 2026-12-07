// Display formatting (US English). DOM-free.

export function formatSavedTime(iso: string): string {
  return new Date(iso).toLocaleTimeString('en-US', { hour: 'numeric', minute: '2-digit' })
}

/** "Dec 31, 2027" from "2027-12-31". */
export function formatDate(date: string): string {
  return new Date(`${date}T00:00:00`).toLocaleDateString('en-US', { month: 'short', day: 'numeric', year: 'numeric' })
}

export function formatDue(date: string): string {
  return date ? `Due ${formatDate(date)}` : 'No due date'
}
