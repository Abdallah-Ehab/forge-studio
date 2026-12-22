// The animations of big moments: they play, they end, they can be skipped, and they can be turned off.
import { expect, openTab, painted, test } from './helpers'

const mock = (until: string, extra = '') => `/?mock=1&until=${until}${extra}`
const shot = (name: string) => ({ path: `test-results/effects-${name}.png` })

test('the assembly comes together and ends where it was', async ({ page }) => {
  await page.goto(mock('G4'))
  await openTab(page, '3D model')
  const scene = page.getByTestId('cad-scene')
  const canvas = page.locator('[data-testid=cad-scene] canvas')
  await expect.poll(() => painted(page, '[data-testid=cad-scene] canvas')).toBeGreaterThan(0.1)
  await page.waitForTimeout(500)
  const before = await canvas.screenshot()
  await page.getByRole('button', { name: 'Assemble' }).click()
  await expect(scene).toHaveAttribute('data-assembling', 'true')
  await page.waitForTimeout(900)
  await page.screenshot(shot('assemble'))
  await expect(scene).toHaveAttribute('data-assembling', 'false', { timeout: 8000 })
  await expect.poll(async () => (await canvas.screenshot()).equals(before)).toBe(true)
  await page.screenshot(shot('assembled'))

  await page.getByRole('button', { name: 'Assemble' }).click()
  await canvas.click({ position: { x: 20, y: 300 } })
  await expect(scene).toHaveAttribute('data-assembling', 'false', { timeout: 500 })
})

test('an approval is asked for and given', async ({ page }) => {
  await page.goto(mock('G1', '&speed=8'))
  await expect(page.getByTestId('gate-card')).toBeVisible()
  await page.getByRole('button', { name: 'Approve concept' }).click()
  await expect(page.getByTestId('sweep')).toBeAttached()
  await page.waitForTimeout(450)
  await page.screenshot(shot('approved'))
  await expect(page.locator('.stage-lit')).toContainText('Circuit')
  await expect(page.getByTestId('gate-card')).toHaveClass(/\bask\b/, { timeout: 30_000 }) // the next one arrives live
})

test('effects can be turned off, and that is remembered', async ({ page }) => {
  await page.goto(mock('G4'))
  const effects = page.getByRole('combobox', { name: 'Effects' })
  await expect(effects).toHaveValue('full')
  await effects.selectOption('none')
  await page.reload()
  await expect(effects).toHaveValue('none')
  await openTab(page, '3D model')
  await expect(page.getByTestId('cad-scene')).toBeVisible()
  await expect(page.getByRole('button', { name: 'Assemble' })).toHaveCount(0)
  await effects.selectOption('few')
  await page.getByRole('button', { name: 'Assemble' }).click()
  await expect(page.getByTestId('cad-scene')).toHaveAttribute('data-assembling', 'false', { timeout: 5000 })
})

test.describe('when the system asks for less motion', () => {
  test.use({ contextOptions: { reducedMotion: 'reduce' } })
  test('effects start low', async ({ page }) => {
    await page.goto(mock('G1'))
    await expect(page.getByRole('combobox', { name: 'Effects' })).toHaveValue('few')
  })
})
