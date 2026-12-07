import { test } from 'node:test'
import assert from 'node:assert/strict'
import type { HeatmapCell, HeatmapColumn } from '../src/api/types.ts'
import { HIDDEN_SR, LEGEND, cellDetail, cellSrText, cellText, heatLevel } from '../src/lib/heatmap.ts'

test('heat levels: 0% is its own level, then four bands', () => {
  const shares = [0, 1, 24, 25, 49, 50, 74, 75, 100]
  assert.deepEqual(shares.map(heatLevel), [0, 1, 1, 2, 2, 3, 3, 4, 4])
  assert.equal(heatLevel(null), null)
})

const column: HeatmapColumn = { id: 'all', label: 'Whole team', people: 12, hidden: null }
const smallColumn: HeatmapColumn = { id: 'dq', label: 'Data quality', people: null, hidden: 'group-too-small' }
const visible: HeatmapCell = { columnId: 'all', people: 10, share: 83, hidden: false }
const hidden: HeatmapCell = { columnId: 'g', people: null, share: null, hidden: true }

test('a visible cell shows its share and its count, never colour alone', () => {
  assert.equal(cellText(visible, column), '83%')
  assert.equal(cellDetail(visible, column), '10 of 12')
  assert.equal(cellSrText(visible, column), '83%, 10 of 12 people')
})

test('every hidden cell reads the same, carries no number, and says nothing about why', () => {
  assert.equal(cellText(hidden, column), 'Hidden')
  assert.equal(cellSrText(hidden, column), HIDDEN_SR)
  assert.equal(cellDetail(hidden, column), null)
  assert.doesNotMatch(cellSrText(hidden, column), /\d/)
})

test('a group too small to show gets a dash, marked at the column level', () => {
  assert.equal(cellText(hidden, smallColumn), '—')
  assert.match(cellSrText(hidden, smallColumn), /fewer than 5 people/)
})

test('the legend runs from 0% to one hidden marker and the small-group dash', () => {
  assert.deepEqual(
    LEGEND.map((l) => l.level),
    [0, 1, 2, 3, 4, null, null],
  )
  assert.deepEqual(
    LEGEND.filter((l) => l.hidden).map((l) => l.glyph ?? null),
    [null, '—'],
  )
})
