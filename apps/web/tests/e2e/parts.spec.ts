// Changing parts in the 3D tab, against a real server and real geometry.
import { execFile } from 'node:child_process'
import { join } from 'node:path'
import { promisify } from 'node:util'
import { type Page } from '@playwright/test'
import { expect, openTab, painted, test } from './helpers'
import { BASE, BIN, ForgeServer, START_MS } from './server'

let server: ForgeServer
test.beforeAll(async () => {
  test.setTimeout(START_MS + 90_000)
  server = await ForgeServer.create()
  await promisify(execFile)(join(BIN, 'python'), [join(import.meta.dirname, 'seed_parts.py'), 'Plates', 'Finished'], { env: server.env })
  await server.start()
})
test.afterAll(async () => { await server?.remove() })

const open = async (page: Page, project: string, part: string) => {
  await page.goto(`${BASE}/?project=${project}`)
  await page.getByLabel('Effects', { exact: true }).selectOption('none')
  await openTab(page, '3D model')
  await expect.poll(() => painted(page, '[data-testid=cad-scene] canvas')).toBeGreaterThan(0.02)
  await page.getByRole('list', { name: 'Parts' }).getByRole('button', { name: part }).click()
}
/** The size that the 3D view measures at the selected part, and the picture of it. */
const measured = async (page: Page) => (await page.getByTestId('scene-label').allTextContents()).join(' ')

test.describe('dimensions', () => {
  test.use({ allowErrors: [/status of 422/] })
  test('a dimension changes the part, and a bad one is refused', async ({ page }) => {
    await open(page, 'plates', 'Side plate (left)')
    await page.getByRole('button', { name: 'Dimensions' }).click()
    await expect.poll(() => measured(page)).toMatch(/80/)
    const form = page.getByRole('form', { name: 'Dimensions of Side plate' })
    const length = form.getByLabel('Length')
    await expect(length).toHaveValue('80')
    const canvas = page.locator('[data-testid=cad-scene] canvas')
    const before = await canvas.screenshot()
    await length.fill('140')
    await expect(form).toContainText('used 2 times')
    await page.screenshot({ path: 'test-results/dimensions-editing.png' })
    await form.getByRole('button', { name: 'Change the part' }).click()
    await expect(form.getByRole('status')).toContainText('Earlier checks and simulations no longer count')
    await form.getByRole('button', { name: 'Check if parts overlap' }).click()
    await expect(form).toContainText('No parts overlap.')
    await expect.poll(() => measured(page)).toMatch(/140/)
    await expect.poll(async () => (await canvas.screenshot()).equals(before)).toBe(false)
    await page.screenshot({ path: 'test-results/dimensions-changed.png' })

    await length.fill('-5')
    await length.press('Enter')
    await expect(form.getByRole('alert')).toHaveText('Length must be more than 0 mm')
    await form.getByLabel('Corner radius').fill('30')
    await length.fill('140')
    await length.press('Enter')
    await expect(form.getByRole('alert')).toContainText('stays as it was. Reason: corner radius must be below half')
    await page.screenshot({ path: 'test-results/dimensions-refused.png' })
    expect(await measured(page)).toMatch(/140/)
    await length.fill('wide')
    await length.press('Enter')
    await expect(form.getByRole('alert')).toHaveText('Length must be a number, such as 140.')
    await form.getByRole('button', { name: 'Cancel' }).click()
    await expect(length).toHaveValue('140')
    await page.reload()
    await openTab(page, '3D model')
    await page.getByRole('list', { name: 'Parts' }).getByRole('button', { name: 'Side plate (left)' }).click()
    await expect(length).toHaveValue('140')
  })
})

test('parts that can’t be changed say why', async ({ page }) => {
  await open(page, 'plates', 'Cube')
  const why = page.getByTestId('dimensions-why')
  await expect(why).toContainText('has no named dimensions')
  await page.getByRole('list', { name: 'Parts' }).getByRole('button', { name: 'Servo' }).click()
  await expect(why).toContainText('This is a bought part')
})

test('after the final approval, the way to a change is to reopen it', async ({ page }) => {
  await open(page, 'finished', 'Side plate (left)')
  const why = page.getByTestId('dimensions-why')
  await expect(why).toContainText('Final design is approved, so the parts are locked')
  await page.screenshot({ path: 'test-results/dimensions-locked.png' })
  await why.getByRole('button', { name: 'Reopen final design…' }).click()
  await page.getByRole('dialog').getByRole('button', { name: 'Reopen final design' }).click()
  await expect(page.getByRole('form', { name: 'Dimensions of Side plate' }).getByLabel('Length')).toHaveValue('80')
})
