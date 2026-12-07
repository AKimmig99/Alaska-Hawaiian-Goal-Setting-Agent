import { test } from 'node:test'
import assert from 'node:assert/strict'
import { api, proposalIdToSend } from '../src/api/client.ts'
import { emptyGoal, type GoalDraft } from '../src/lib/goal-form.ts'

const ID = '0123456789abcdef0123456789abcdef'

/** Runs `call` with fetch stubbed, and returns the JSON body it sent. */
async function sentBody(call: () => Promise<unknown>): Promise<Record<string, unknown>> {
  const real = globalThis.fetch
  let body = ''
  globalThis.fetch = (async (_url: unknown, init?: RequestInit) => {
    body = String(init?.body ?? '')
    return new Response(JSON.stringify({ id: 'x', savedAt: '2027-01-01T00:00:00Z', initiatives: [] }), { status: 200 })
  }) as typeof fetch
  try {
    await call()
  } finally {
    globalThis.fetch = real
  }
  return JSON.parse(body)
}

const coach = (over: Partial<GoalDraft> = {}): GoalDraft => ({ ...emptyGoal('g1'), description: 'x', source: 'coach', proposalId: ID, ...over })

test('saving a coach goal sends its proposal id as draftId', async () => {
  assert.equal((await sentBody(() => api.saveDraft('noor', coach(), ['g1']))).draftId, ID)
})

test('an edited coach goal still sends it', async () => {
  assert.equal((await sentBody(() => api.saveDraft('noor', coach({ source: 'coach-edited' }), ['g1']))).draftId, ID)
})

test('a goal the person wrote sends none, even if a stale id is attached', async () => {
  assert.equal('draftId' in (await sentBody(() => api.saveDraft('noor', { ...emptyGoal('g1'), description: 'x' }, ['g1']))), false)
  assert.equal(proposalIdToSend(coach({ source: 'self' })), undefined)
})

test('a goal from a server that sent no id sends none', async () => {
  assert.equal('draftId' in (await sentBody(() => api.saveDraft('noor', coach({ proposalId: undefined }), ['g1']))), false)
})

test('a revision saved from a coach draft sends the id too', async () => {
  assert.equal((await sentBody(() => api.saveRevision('noor', 'G4-1009', coach()))).draftId, ID)
  assert.equal('draftId' in (await sentBody(() => api.saveRevision('noor', 'G4-1009', { ...coach(), source: 'self' }))), false)
})
