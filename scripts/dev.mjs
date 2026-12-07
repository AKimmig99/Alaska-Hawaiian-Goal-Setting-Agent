// Starts the FastAPI app, waits until it answers, then starts Vite. Ctrl-C (or either process
// exiting) stops both. Set PYTHON to choose the interpreter (default: python3).
import { spawn } from 'node:child_process'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'

const python = process.env.PYTHON || 'python3'
const root = fileURLToPath(new URL('..', import.meta.url))
const health = 'http://127.0.0.1:8000/api/health'

const children = []
let stopping = false

function start(cmd, args, name, env = process.env) {
  const child = spawn(cmd, args, { cwd: root, stdio: 'inherit', env })
  children.push(child)
  child.on('exit', (code) => stop(code ?? 1, `${name} exited`))
  child.on('error', (err) => stop(1, `${name} failed to start: ${err.message}`))
  return child
}

function stop(code, why) {
  if (stopping) return
  stopping = true
  if (why && code) console.error(`\n[dev] ${why}`)
  for (const c of children) if (c.exitCode === null) c.kill('SIGTERM')
  process.exitCode = code
}

process.on('SIGINT', () => stop(0))
process.on('SIGTERM', () => stop(0))

// A second `npm run dev` (e.g. a second preview launch) reuses a Goal Coach API that is already
// running instead of failing on the busy port. Anything else on :8000 still fails loudly.
async function goalCoachApiRunning() {
  try {
    const res = await fetch(health)
    return res.ok && (await res.json()).coach === 'scripted_stub'
  } catch {
    return false
  }
}

if (await goalCoachApiRunning()) {
  console.log('[dev] Reusing the Goal Coach API already running on 127.0.0.1:8000')
} else {
  start(
    python,
    ['-m', 'uvicorn', 'app.web:api', '--app-dir', 'backend', '--host', '127.0.0.1', '--port', '8000', '--reload', '--reload-dir', 'backend'],
    'API',
    // The demo reset is off unless asked for (it fails closed); this launcher is for local demos only.
    { ...process.env, DEMO_RESET_ENABLED: process.env.DEMO_RESET_ENABLED ?? '1', GOAL_COACH_AUTO_MIGRATE: process.env.GOAL_COACH_AUTO_MIGRATE ?? '1' },
  )
}

const deadline = Date.now() + 15000
while (!stopping) {
  try {
    if ((await fetch(health)).ok) break
  } catch {
    // not up yet
  }
  if (Date.now() > deadline) {
    stop(1, `API did not answer at ${health} within 15s`)
    break
  }
  await new Promise((r) => setTimeout(r, 200))
}

if (!stopping) {
  const vite = join(root, 'node_modules', 'vite', 'bin', 'vite.js')
  start(process.execPath, [vite, ...process.argv.slice(2)], 'Vite')
}
