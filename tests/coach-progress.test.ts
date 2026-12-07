import { test } from 'node:test'
import assert from 'node:assert/strict'
import { PROGRESS_STEPS, progressFor, progressIndex } from '../src/lib/coach-progress.ts'

test('progress maps every coach step onto the five visible stages', () => {
  assert.equal(PROGRESS_STEPS.length, 5)
  assert.deepEqual(
    (['intro', 'workType', 'workDetail', 'focus', 'focusDetail', 'measure', 'draft'] as const).map(progressIndex),
    [0, 0, 0, 1, 2, 3, 4],
  )
})

test('the reflection has its own three stages', () => {
  const at = (step: Parameters<typeof progressFor>[1]) => progressFor('reflect', step).index
  assert.deepEqual(
    progressFor('reflect', 'intro').steps.map((s) => s.label),
    ['How it went', 'Next step', 'Draft'],
  )
  assert.deepEqual((['intro', 'reflectProgress', 'reflectFollowUp', 'reflectNext', 'reflectDone', 'draft'] as const).map(at), [0, 0, 0, 1, 1, 2])
  assert.equal(progressFor('goal', 'measure').index, 3)
})
