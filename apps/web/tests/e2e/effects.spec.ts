// The animations of big moments: they play, they end, they can be skipped, and they can be turned off.
import { expect, openTab, test } from './helpers'

const mock = (until: string, extra = '') => `/?mock=1&until=${until}${extra}`
const shot = (name: string) => ({ path: `test-results/effects-${name}.png` })

test('an assembly that is new to the user comes together once, and a click skips it', async ({ page }) => {
  const scene = page.getByTestId('cad-scene')
  const canvas = page.locator('[data-testid=cad-scene] canvas')
  await page.goto(mock('G4'))
  await openTab(page, '3D model')
  await expect(scene).toHaveAttribute('data-assembling', 'true')
  await page.waitForTimeout(1300)
  await page.screenshot(shot('assemble'))
  await expect(scene).toHaveAttribute('data-assembling', 'false', { timeout: 8000 })
  await page.waitForTimeout(300)
  const after = await canvas.screenshot()
  await page.screenshot(shot('assembled'))

  await page.reload()
  await openTab(page, '3D model')
  await expect(scene).toHaveAttribute('data-assembling', 'false')
  await expect.poll(async () => (await canvas.screenshot()).equals(after), { timeout: 10_000 }).toBe(true) // it ended in the right place
  await expect(scene).toHaveAttribute('data-assembling', 'false')

  await page.evaluate(() => localStorage.removeItem('forge.seen'))
  await page.reload()
  await openTab(page, '3D model')
  await expect(scene).toHaveAttribute('data-assembling', 'true')
  await canvas.click({ position: { x: 20, y: 300 } })
  await expect(scene).toHaveAttribute('data-assembling', 'false', { timeout: 500 })
  await page.reload() // a skipped one counts as seen
  await openTab(page, '3D model')
  await expect(scene).toHaveAttribute('data-assembling', 'false')
})

test('places can be clicked right away: parts on their way are then where they belong', async ({ page }) => {
  const scene = page.getByTestId('cad-scene')
  const told = page.getByRole('status', { name: 'Measured' })
  const measure = async () => {
    const box = (await page.locator('[data-testid=cad-scene] canvas').boundingBox())!
    for (const [x, y] of [[0.42, 0.5], [0.6, 0.55]] as const) await page.mouse.click(box.x + box.width * x, box.y + box.height * y)
    await expect(told).toContainText('apart')
    return told.textContent()
  }
  await page.goto(mock('G4'))
  await openTab(page, '3D model')
  await expect(scene).toHaveAttribute('data-assembling', 'true')
  await page.waitForTimeout(600)
  await page.getByRole('button', { name: 'Measure' }).click()
  const atOnce = await measure()
  await page.waitForTimeout(1500)
  await expect(scene).toHaveAttribute('data-assembling', 'false')
  expect(await measure()).toBe(atOnce) // a third click begins again
})

test('the finished assembly comes together when the agent asks for the last approval', async ({ page }) => {
  await page.goto(mock('G3', '&speed=8'))
  await openTab(page, '3D model')
  await page.getByRole('button', { name: /^Approve/ }).click()
  const scene = page.getByTestId('cad-scene')
  await expect(page.getByRole('button', { name: 'Approve final design' })).toBeVisible({ timeout: 40_000 })
  await expect(scene).toHaveAttribute('data-assembling', 'true')
  await expect(scene).toHaveAttribute('data-assembling', 'false', { timeout: 8000 })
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
  const scene = page.getByTestId('cad-scene')
  await expect(scene).toHaveAttribute('data-assembling', 'false')
  await effects.selectOption('few')
  await page.reload()
  await openTab(page, '3D model')
  await expect(scene).toHaveAttribute('data-assembling', 'true')
  await expect(scene).toHaveAttribute('data-assembling', 'false', { timeout: 8000 })
})

test.describe('when the system asks for less motion', () => {
  test.use({ contextOptions: { reducedMotion: 'reduce' } })
  test('effects start low', async ({ page }) => {
    await page.goto(mock('G1'))
    await expect(page.getByRole('combobox', { name: 'Effects' })).toHaveValue('few')
  })
})
