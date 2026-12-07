// Hash routes for the three views. DOM-free: useHashRoute wraps this with hashchange.
//   #/goals            My goals (the default; an empty or unknown hash lands here too)
//   #/team             Team goals, roster only
//   #/team/<ref>       Team goals, one person's submitted goals
//   #/insights         Team insights
//   #/admin            Goal coach controls (the kill switch)
// Only people leaders get the team views, and only admins the admin view; anyone else is sent to My goals.
// Hiding the view is convenience only: the server refuses the admin API to anyone outside the admin group.

export type View = { kind: 'goals' } | { kind: 'team'; personRef: string | null } | { kind: 'insights' } | { kind: 'admin' }

// Same pattern the backend accepts for a ref (backend/app/careerrunway/adapter.py).
const REF = /^[A-Za-z0-9-]{1,64}$/

// A hand-edited hash can hold a broken escape ("%E0%A4%A"); that must not throw during render.
function safeDecode(part: string): string | null {
  try {
    return decodeURIComponent(part)
  } catch {
    return null
  }
}

export function parseHash(hash: string, hasTeam: boolean, isAdmin = false): View {
  const parts = hash.replace(/^#\/?/, '').split('/').filter(Boolean)
  if (hasTeam && parts[0] === 'team') {
    const ref = parts[1] ? safeDecode(parts[1]) : null
    return { kind: 'team', personRef: ref && REF.test(ref) ? ref : null }
  }
  if (hasTeam && parts[0] === 'insights' && parts.length === 1) return { kind: 'insights' }
  if (isAdmin && parts[0] === 'admin' && parts.length === 1) return { kind: 'admin' }
  return { kind: 'goals' }
}

export function hashFor(view: View): string {
  switch (view.kind) {
    case 'goals':
      return '#/goals'
    case 'team':
      return view.personRef ? `#/team/${encodeURIComponent(view.personRef)}` : '#/team'
    case 'insights':
      return '#/insights'
    case 'admin':
      return '#/admin'
  }
}

export function viewTitle(view: View): string {
  switch (view.kind) {
    case 'goals':
      return 'My goals · Goal Coach (demo)'
    case 'team':
      return 'Team goals · Goal Coach (demo)'
    case 'insights':
      return 'Team insights · Goal Coach (demo)'
    case 'admin':
      return 'Admin · Goal Coach (demo)'
  }
}
