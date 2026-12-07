// Keyboard focus visibility. axe does not judge focus indicators, so this tabs through a screen and, for every element
// that takes focus, checks the indicator the browser actually paints (outline, else box-shadow ring, else a border
// colour change) is there and has at least 3:1 contrast (WCAG 1.4.11) with the background around it.
import { expect } from '@playwright/test'

export async function expectVisibleFocus(page, state, { tabs = 40, within } = {}) {
  // One Tab at a time, so :focus-visible applies (keyboard modality), checking the focused element after each.
  const bad = []
  for (let i = 0; i < tabs; i++) {
    await page.keyboard.press('Tab')
    const r = await page.evaluate(checkActive, within ?? null)
    if (r) bad.push(r)
  }
  expect.soft(bad, `focus visibility in state "${state}"`).toEqual([])
}

function checkActive(within) {
  const parse = (c) => {
    const m = c.match(/rgba?\(([^)]+)\)|color\(srgb ([^)]+)\)/)
    if (!m) return null
    if (m[2]) {
      const [r, g, b, a = 1] = m[2].replace('/', ' ').split(/\s+/).filter(Boolean).map(Number)
      return [r * 255, g * 255, b * 255, a]
    }
    const p = m[1].split(/[,\s/]+/).filter(Boolean).map(Number)
    return [p[0], p[1], p[2], p[3] ?? 1]
  }
  const over = (top, under) => [0, 1, 2].map((i) => top[i] * top[3] + under[i] * (1 - top[3])).concat(1)
  const lum = ([r, g, b]) => {
    const f = (v) => ((v /= 255) <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4)
    return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b)
  }
  const ratio = (a, b) => {
    const [hi, lo] = [lum(a), lum(b)].sort((x, y) => y - x)
    return (hi + 0.05) / (lo + 0.05)
  }
  const el = document.activeElement
  const root = within ? document.querySelector(within) : document.body
  if (!el || el === document.body || !root || !root.contains(el)) return null
  // A date input whose own calendar button holds focus: the input matches neither :focus nor :focus-visible and the
  // browser paints that button's ring itself (not readable from computed style; see docs/auro/focus-*.png).
  if (el.matches('input[type="date"]') && !el.matches(':focus')) return null
  const stack = []
  for (let e = el.parentElement; e; e = e.parentElement) {
    const c = parse(getComputedStyle(e).backgroundColor)
    if (c && c[3] > 0) {
      stack.push(c)
      if (c[3] === 1) break
    }
  }
  const bg = stack.reverse().reduce((under, c) => over(c, under), [255, 255, 255, 1])
  const cs = getComputedStyle(el)
  let best = 0
  let how = 'none'
  if (cs.outlineStyle !== 'none' && parseFloat(cs.outlineWidth) > 0) {
    const c = parse(cs.outlineColor)
    if (c) {
      best = ratio(over(c, bg), bg)
      how = 'outline'
    }
  }
  if (best < 3 && cs.boxShadow !== 'none') {
    for (const part of cs.boxShadow.split(/,(?![^(]*\))/)) {
      const c = parse(part)
      if (c && c[3] > 0) {
        const r = ratio(over(c, bg), bg)
        if (r > best) {
          best = r
          how = 'box-shadow'
        }
      }
    }
  }
  if (best < 3) {
    const c = parse(cs.borderTopColor)
    if (c && parseFloat(cs.borderTopWidth) > 0) {
      const r = ratio(over(c, bg), bg)
      if (r > best) {
        best = r
        how = 'border'
      }
    }
  }
  if (best >= 3) return null
  const label = `${el.tagName.toLowerCase()}${el.className ? '.' + String(el.className).trim().split(/\s+/).join('.') : ''} "${(el.getAttribute('aria-label') || el.textContent || '').trim().slice(0, 30)}"`
  return `${label}: ${how} contrast ${best.toFixed(2)}:1 (< 3:1)`
}
