// axe-core accessibility scan used by csp.spec.mjs after every screen state. WCAG 2.0/2.1 A and AA, whole page,
// no rule disabled and no element excluded: any violation (colour contrast included) fails the test.
import AxeBuilder from '@axe-core/playwright'
import { expect } from '@playwright/test'

const TAGS = ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa']
const NODES_SHOWN = 3

// The app has reveal animations and axe misreads the colour of an element that is mid-transition (opacity), so wait
// until every finite animation and transition has finished and fonts are loaded before scanning.
async function settle(page) {
  await page.evaluate(async () => {
    await document.fonts.ready
    for (let pass = 0; pass < 5; pass++) {
      const running = document.getAnimations().filter((a) => a.effect?.getComputedTiming().iterations !== Infinity)
      if (!running.length) break
      await Promise.allSettled(running.map((a) => a.finished))
    }
    await new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)))
  })
}

function describeViolation(v) {
  const nodes = v.nodes.slice(0, NODES_SHOWN).map((n) => {
    const summary = (n.failureSummary ?? '').replace(/\n/g, '\n        ')
    return `    - ${n.target.join(' ')}\n        ${summary}`
  })
  const more = v.nodes.length > NODES_SHOWN ? `\n    ... and ${v.nodes.length - NODES_SHOWN} more node(s)` : ''
  return `  ${v.id} [${v.impact}] ${v.help} (${v.nodes.length} node(s))\n    ${v.helpUrl}\n${nodes.join('\n')}${more}`
}

export async function expectNoA11yViolations(page, state) {
  await settle(page)
  const { violations } = await new AxeBuilder({ page }).withTags(TAGS).analyze()
  const message = violations.length
    ? `axe: ${violations.length} violation(s) in state "${state}"\n${violations.map(describeViolation).join('\n')}`
    : ''
  // soft: every state is scanned and reported in one run; the test still fails at the end
  expect.soft(violations.length, message).toBe(0)
}
