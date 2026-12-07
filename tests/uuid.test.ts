import { test } from 'node:test'
import assert from 'node:assert/strict'
import { newUuid } from '../src/lib/uuid.ts'

test('newUuid makes distinct v4 UUIDs and does not use crypto.randomUUID', () => {
  const real = globalThis.crypto.randomUUID
  // What a non-secure origin looks like: the method is absent.
  Object.defineProperty(globalThis.crypto, 'randomUUID', { value: undefined, configurable: true })
  try {
    const ids = new Set(Array.from({ length: 200 }, () => newUuid()))
    assert.equal(ids.size, 200)
    for (const id of ids) assert.match(id, /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/)
  } finally {
    Object.defineProperty(globalThis.crypto, 'randomUUID', { value: real, configurable: true })
  }
})
