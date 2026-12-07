// The browser's fetch helper: the CSRF header on every request, the persona header only until the person is signed in.
import assert from 'node:assert/strict'
import { afterEach, test } from 'node:test'
import { api, CSRF_HEADER, setSignedIn } from '../src/api/client.ts'

const realFetch = globalThis.fetch
afterEach(() => {
  globalThis.fetch = realFetch
  setSignedIn(false)
})

function capture(): { calls: { url: string; init: RequestInit }[] } {
  const seen = { calls: [] as { url: string; init: RequestInit }[] }
  globalThis.fetch = (async (url: string | URL | Request, init?: RequestInit) => {
    seen.calls.push({ url: String(url), init: init ?? {} })
    return new Response(JSON.stringify({ drafts: [], endSessionUrl: null }), { status: 200, headers: { 'Content-Type': 'application/json' } })
  }) as typeof fetch
  return seen
}

const headersOf = (init: RequestInit) => new Headers(init.headers)

test('every request carries the CSRF header, reads and writes alike, and the cookie rides along same-origin', async () => {
  const seen = capture()
  await api.drafts('noor')
  await api.deleteDraft('noor', 'abc')
  await api.createSession('noor')
  await api.logout()
  assert.equal(seen.calls.length, 4)
  for (const { init } of seen.calls) {
    assert.equal(headersOf(init).get(CSRF_HEADER), '1')
    assert.equal(init.credentials, 'same-origin')
  }
  assert.deepEqual(seen.calls.map((c) => c.init.method ?? 'GET'), ['GET', 'DELETE', 'POST', 'POST'])
})

test('the demo persona header is sent in the demo and never once the person is signed in', async () => {
  const seen = capture()
  await api.drafts('noor')
  setSignedIn(true)
  await api.drafts('noor')
  await api.me()
  assert.equal(headersOf(seen.calls[0].init).get('X-Demo-Persona'), 'noor')
  assert.equal(headersOf(seen.calls[1].init).get('X-Demo-Persona'), null)
  assert.equal(headersOf(seen.calls[2].init).get('X-Demo-Persona'), null)
  assert.equal(seen.calls[2].url, '/api/me')
})
