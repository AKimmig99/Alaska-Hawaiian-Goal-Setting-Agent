// Screenshots of the main screens for docs/auro/ (before/after the Auro port).
// usage: PLAYWRIGHT_BROWSERS_PATH=.cache/playwright node scripts/auro-screenshots.mjs <baseURL> <outDir> <prefix>
import { chromium } from '@playwright/test'
import { mkdirSync } from 'node:fs'

const [baseURL, outDir, prefix] = process.argv.slice(2)
mkdirSync(outDir, { recursive: true })
const browser = await chromium.launch()
const page = await browser.newPage({ viewport: { width: 1280, height: 900 } })
// Let every finite animation (the `rise`/`fade-in` reveals) finish first: a capture mid-flight shows clipped cards.
const settle = () =>
  page.evaluate(async () => {
    for (let pass = 0; pass < 5; pass++) {
      const running = document.getAnimations().filter((a) => a.effect?.getComputedTiming().iterations !== Infinity)
      if (!running.length) break
      await Promise.allSettled(running.map((a) => a.finished))
    }
    await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)))
  })
const shot = async (name, target = page, opts = {}) => {
  await settle()
  return target.screenshot({ path: `${outDir}/${prefix}-${name}.png`, animations: 'disabled', ...opts })
}

await page.goto(baseURL)
await page.locator('.role-card').waitFor()
await page.waitForTimeout(600)
await shot('role-card', page.locator('.role-card'))
await shot('goals-list', page, { fullPage: true })

await page.getByRole('button', { name: 'Help me write goals' }).first().click()
const dialog = page.locator('dialog.coach-dialog[open]')
await dialog.waitFor()
await page.waitForTimeout(500)
await shot('coach-dialog', dialog)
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
  await page.waitForTimeout(200)
}
await useDraft.waitFor()
await page.waitForTimeout(500)
await shot('draft-card', dialog.locator('.draft-card'))
await useDraft.click()

await page.locator('.persona-chip', { hasText: 'Ken' }).click()
await page.getByRole('link', { name: 'Team goals' }).first().click()
await page.locator('main').getByText(/team/i).first().waitFor()
await page.waitForTimeout(800)
await shot('team-view', page, { fullPage: true })
await page.getByRole('link', { name: 'Team insights' }).first().click()
await page.locator('.heatmap').waitFor()
await page.waitForTimeout(800)
await shot('insights', page, { fullPage: true })

// Keyboard focus evidence (after the Auro port): focused states under docs/auro/focus-*.png.
if (process.env.FOCUS) {
  await page.getByRole('link', { name: 'My goals' }).first().click().catch(() => {})
  await page.locator('.persona-chip', { hasText: 'Noor' }).click()
  await page.evaluate(() => scrollTo(0, 0))
  await page.keyboard.press('Tab')
  await page.keyboard.press('Tab')
  await shot('focus-header', page, { clip: { x: 0, y: 0, width: 1280, height: 160 } })
  await page.locator('.goal-editor textarea').first().focus()
  await page.keyboard.press('Shift+Tab')
  await page.keyboard.press('Tab')
  await shot('focus-field', page.locator('.goal-editor').first())
  await page.getByRole('button', { name: 'Help me write goals' }).first().focus()
  await page.keyboard.press('Shift+Tab')
  await page.keyboard.press('Tab')
  await shot('focus-button', page.locator('.editor-footer, .goal-editor').first())
}
await browser.close()
