import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'

// The heatmap's levels and ink are Auro tokens (src/styles/main.scss); their values come from the
// Alaska token file. Light theme only: Auro has no dark theme.
const scss = readFileSync(new URL('../src/styles/main.scss', import.meta.url), 'utf8')
const tokens = readFileSync(
  new URL('../node_modules/@aurodesignsystem/design-tokens/dist/themes/alaska/CSSCustomProperties--alaska.css', import.meta.url),
  'utf8',
)

function tokenValue(name: string): string {
  const m = new RegExp(`--${name}:\\s*(#[0-9a-fA-F]{6})\\s*;`).exec(tokens)
  assert.ok(m, `${name} is an opaque hex token in the Alaska theme`)
  return m[1]
}

function usedToken(selectorStart: string, property: string): string {
  const start = scss.indexOf(selectorStart)
  assert.ok(start >= 0, selectorStart)
  const block = scss.slice(start, scss.indexOf('}', start))
  const m = new RegExp(`${property}:\\s*var\\(--([a-z0-9-]+)\\)`).exec(block)
  assert.ok(m, `${selectorStart} ${property}`)
  return m[1]
}

function luminance(hex: string): number {
  const [r, g, b] = [1, 3, 5].map((i) => {
    const c = parseInt(hex.slice(i, i + 2), 16) / 255
    return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4
  })
  return 0.2126 * r + 0.7152 * g + 0.0722 * b
}

function contrast(a: string, b: string): number {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x)
  return (hi + 0.05) / (lo + 0.05)
}

test('ink keeps 4.5:1 on every heat level', () => {
  const ink = tokenValue(usedToken('.heat-cell {', 'color'))
  for (let level = 0; level <= 4; level++) {
    const name = usedToken(`.heat-cell[data-level='${level}']`, 'background')
    const bg = tokenValue(name)
    assert.ok(contrast(ink, bg) >= 4.5, `heat-${level} ${name} ${bg}: ${contrast(ink, bg).toFixed(2)}`)
  }
})
