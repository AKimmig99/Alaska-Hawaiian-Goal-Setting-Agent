// Display rules for the team insights heatmap. DOM-free.

import type { HeatmapCell, HeatmapColumn } from '../api/types.ts'

export type HeatLevel = 0 | 1 | 2 | 3 | 4

/** 0 for 0%, then four bands. Null for a hidden cell. */
export function heatLevel(share: number | null): HeatLevel | null {
  if (share === null) return null
  if (share <= 0) return 0
  if (share < 25) return 1
  if (share < 50) return 2
  if (share < 75) return 3
  return 4
}

// Every hidden cell reads the same, whatever the reason, so the marker narrows nothing. A group
// too small to show at all is marked at the column level, with a dash in each of its cells.
export const HIDDEN_TEXT = 'Hidden'
export const HIDDEN_SR = 'Hidden to protect small groups'
export const SMALL_GROUP_TEXT = '—'
export const SMALL_GROUP_SR = 'Hidden: this group has fewer than 5 people'

/** The big visible text in a cell: "83%", "Hidden" or a dash. */
export function cellText(cell: HeatmapCell, column: HeatmapColumn): string {
  if (column.hidden) return SMALL_GROUP_TEXT
  return cell.hidden ? HIDDEN_TEXT : `${cell.share}%`
}

/** The small line under a visible cell: "10 of 12". */
export function cellDetail(cell: HeatmapCell, column: HeatmapColumn): string | null {
  if (cell.hidden || cell.people === null || column.people === null) return null
  return `${cell.people} of ${column.people}`
}

/** What a screen reader hears for the cell (the row and column headers give the context). */
export function cellSrText(cell: HeatmapCell, column: HeatmapColumn): string {
  if (column.hidden) return SMALL_GROUP_SR
  if (cell.hidden) return HIDDEN_SR
  return `${cell.share}%, ${cell.people} of ${column.people} people`
}

export interface LegendItem {
  key: string
  label: string
  level: HeatLevel | null
  /** A hatched swatch; with `glyph`, the dash used for a group too small to show. */
  hidden?: boolean
  glyph?: string
}

export const LEGEND: readonly LegendItem[] = [
  { key: 'l0', label: '0%', level: 0 },
  { key: 'l1', label: '1–24%', level: 1 },
  { key: 'l2', label: '25–49%', level: 2 },
  { key: 'l3', label: '50–74%', level: 3 },
  { key: 'l4', label: '75–100%', level: 4 },
  { key: 'hidden', label: 'Hidden to protect small groups', level: null, hidden: true },
  { key: 'small', label: 'Group of fewer than 5 people, not shown', level: null, hidden: true, glyph: SMALL_GROUP_TEXT },
]
