// Walks every screen of the production-mode build and fails on any Content Security Policy violation
// or any request that leaves the origin, and runs an axe-core WCAG 2.x A/AA scan (e2e/axe.mjs) after every screen
// state. `npm run test:csp` builds first (see package.json).
import { expect, test } from '@playwright/test'
import { expectNoA11yViolations } from './axe.mjs'
import { expectVisibleFocus } from './focus.mjs'

test('no CSP violation and no off-origin request on any screen', async ({ page, baseURL, browserName }) => {
  test.setTimeout(180_000)
  const violations = []
  const offOrigin = []
  const consoleCsp = []
  await page.exposeFunction('__reportCsp', (v) => violations.push(v))
  await page.addInitScript(() => {
    document.addEventListener('securitypolicyviolation', (e) => {
      window.__reportCsp(`${e.violatedDirective} blocked ${e.blockedURI || 'inline'} at ${e.sourceFile || location.href}:${e.lineNumber}`)
    })
  })
  page.on('request', (r) => {
    if (!r.url().startsWith(baseURL) && !r.url().startsWith('blob:')) offOrigin.push(r.url())
  })
  page.on('console', (m) => {
    if (/content security policy/i.test(m.text())) consoleCsp.push(m.text())
  })

  // My goals, as the first person: role card, goal editor.
  await page.goto('/')
  await expect(page.getByRole('group', { name: 'Demo person' })).toBeVisible()

  // A warning state on screen (so axe checks it): the description counter near its limit. Typed before the first axe
  // scan and followed by a reload. Skipped in Firefox: in the Playwright image (aarch64 Firefox) the content process
  // segfaults whenever a textarea is edited and axe runs in the same page (either order; reproduced with
  // wcag2a rules only). Only that combination skips (Firefox on arm64, read in the test process, i.e. inside the container); it
  // re-enables automatically on amd64, e.g. Alaska's pipeline. Firefox still checks the other warning state below (the revision chip, no typing needed).
  if (!(browserName === 'firefox' && process.arch === 'arm64')) {
    const description = page.getByLabel(/Goal Description/).first()
    await description.fill('Plan the work with the team and report on progress. '.repeat(9).slice(0, 460))
    await expect(page.locator('.counter-near').first()).toBeVisible()
    await expect(page.locator('.counter-near').first()).toContainText('near the limit')
    await expectNoA11yViolations(page, 'Warning state: counter near the limit')
    await page.reload()
  }
  await expect(page.locator('.role-card')).toBeVisible()

  await expect(page.locator('.role-card')).toBeVisible()
  await expect(page.locator('.sources-strip, [class*="sources"]').first()).toBeVisible()
  await expectNoA11yViolations(page, 'My goals (role card, goal editor)')

  // The goal editor must be as wide as its column (a past screenshot looked clipped: it was a capture artifact).
  const editorBox = await page.locator('.goal-editor').first().boundingBox()
  const mainBox = await page.locator('main').boundingBox()
  expect(editorBox.width, 'goal editor width vs main').toBeGreaterThan(mainBox.width * 0.5)

  // Keyboard-only pass: every focus stop has a visible indicator.
  await expectVisibleFocus(page, 'My goals, keyboard', { tabs: 45 })
  await page.evaluate(() => document.activeElement?.blur())

  // Another warning state: the revision chip (a .chip-warn), and the revision editor's own focus.
  await page.getByRole('button', { name: /^Revise/ }).first().click()
  await expect(page.locator('.chip-warn').first()).toBeVisible()
  await expectNoA11yViolations(page, 'Warning state: revision chip')
  await page.getByRole('button', { name: /Close/ }).first().click()

  // Persona switch.
  const chips = page.locator('.persona-chip')
  await chips.nth(1).click()
  await expect(chips.nth(1)).toHaveAttribute('aria-pressed', 'true')
  await expect(page.locator('.role-card')).toBeVisible()
  await expectNoA11yViolations(page, 'My goals after persona switch')
  await chips.nth(0).click()
  await expect(chips.nth(0)).toHaveAttribute('aria-pressed', 'true')

  // The full coach dialog to a draft, then use it and save.
  await page.getByRole('button', { name: 'Help me write goals' }).first().click()
  const dialog = page.locator('dialog.coach-dialog[open]')
  await expect(dialog).toBeVisible()
  await expectNoA11yViolations(page, 'Coach dialog open')
  await expectVisibleFocus(page, 'Coach dialog, keyboard', { tabs: 12, within: 'dialog.coach-dialog[open]' })
  const useDraft = dialog.getByRole('button', { name: 'Use this draft' })
  for (let step = 0; step < 14 && !(await useDraft.isVisible()); step++) {
    const quick = dialog.locator('.quick-replies')
    await quick.locator('button:not([disabled]):not(.btn)').first().waitFor({ timeout: 10_000 }).catch(() => {})
    const multi = quick.locator('.multi')
    if (await multi.count()) {
      await multi.locator('.reply-chip').first().click()
      await multi.getByRole('button', { name: /Continue/ }).click()
    } else if (await quick.locator('button').count()) {
      await quick.locator('button').first().click()
    }
    await page.waitForTimeout(150)
  }
  await expect(useDraft).toBeVisible({ timeout: 10_000 })
  await expectNoA11yViolations(page, 'Coach dialog, draft shown')
  // Buttons whose icons were dropped or swapped must still show their words, not only an accessible name.
  for (const label of ['Use this draft', 'Try another angle', 'Start over']) {
    await expect(dialog.getByRole('button', { name: label })).toContainText(label)
  }
  await expectVisibleFocus(page, 'Coach dialog draft, keyboard', { tabs: 14, within: 'dialog.coach-dialog[open]' })
  await useDraft.click()
  await expect(dialog).toBeHidden()
  // Save and Remove lost their icons' meaning (no save/trash icon in Auro): the words must be visible text.
  await expect(page.getByRole('button', { name: /^Save$/ }).first()).toContainText('Save')
  await page.getByRole('button', { name: /^Save$/ }).first().click()
  await expect(page.getByText(/Saved/).first()).toBeVisible()
  await expectNoA11yViolations(page, 'My goals, saved')

  // Team view and insights, as a leader.
  await page.locator('.persona-chip', { hasText: 'Ken' }).click()
  await page.getByRole('link', { name: 'Team goals' }).first().click()
  await expect(page).toHaveURL(/#\/team/)
  await expect(page.locator('main')).toContainText(/team/i)
  await expectNoA11yViolations(page, 'Team goals')
  await expectVisibleFocus(page, 'Team goals, keyboard', { tabs: 25 })
  const person = page.locator('.team-roster a, .team-roster button').first()
  if (await person.count()) {
    await person.click()
    await expectNoA11yViolations(page, "A team member's goals")
    await expectVisibleFocus(page, 'Team member, keyboard', { tabs: 20 })
  }
  await page.getByRole('link', { name: 'Team insights' }).first().click()
  await expect(page).toHaveURL(/#\/insights/)
  await expect(page.locator('main')).toContainText(/insight|heat|theme/i)
  await expectNoA11yViolations(page, 'Team insights')
  await expectVisibleFocus(page, 'Team insights, keyboard', { tabs: 25 })

  // Back to My goals and reset the demo (the footer button).
  await page.getByRole('link', { name: 'My goals' }).first().click()
  await expectNoA11yViolations(page, 'My goals, back')
  await page.getByRole('button', { name: 'Reset demo' }).click()
  await page.waitForTimeout(500)

  expect(violations, 'securitypolicyviolation events').toEqual([])
  expect(consoleCsp, 'CSP console errors').toEqual([])
  expect(offOrigin, 'requests that left the origin').toEqual([])
})
