// The views on real backend output (see seed.py), since mocks can only be as right as our reading of the data format.
import { execFile } from 'node:child_process'
import { readFile } from 'node:fs/promises'
import { join } from 'node:path'
import { promisify } from 'node:util'
import { expect, openTab, painted, test } from './helpers'
import { BASE, BIN, ForgeServer, START_MS } from './server'

let server: ForgeServer
test.beforeAll(async () => {
  test.setTimeout(START_MS + 150_000)
  server = await ForgeServer.create()
  await promisify(execFile)(join(BIN, 'python'), [join(import.meta.dirname, 'seed.py')], { env: server.env })
  await server.start()
})
test.afterAll(async () => { await server?.remove() })

test('a circuit simulated by ngspice', async ({ page }) => {
  await page.goto(`${BASE}/?project=real-output`)
  await openTab(page, 'Schematic')
  await expect(page.locator('[data-ref]')).toHaveCount(5)
  await expect(page.locator('[data-ref=U1]')).toContainText('esp32-devkitc-32e')
  await openTab(page, 'Circuit sim')
  await expect(page.getByTestId('time')).toContainText('of 60.0 ms')
  await expect(page.getByTestId('scope-A')).toContainText('M1')
  await expect(page.getByTestId('badge-M1')).toBeVisible()
  await expect(page.getByText(/no current data/)).toHaveCount(0) // every wire has its current channels
})

test('the live circuit reacts to its switch and sliders', async ({ page }) => {
  await page.goto(`${BASE}/?project=button-light`)
  await openTab(page, 'Live circuit')
  const bench = page.getByTestId('bench')
  const problems = page.getByRole('region', { name: 'Problems' })
  const button = page.locator('[data-ref=SW1]')
  await expect(problems).toContainText('No limits exceeded')
  await expect(button).toHaveAttribute('aria-pressed', 'false')
  await button.click()
  await expect(button).toHaveAttribute('aria-pressed', 'true')
  await expect(page.getByRole('switch', { name: /^SW1/ })).toHaveText('Pressed')
  await expect(bench).toHaveAttribute('data-busy', 'false')

  const current = page.getByTestId('scope-A')
  await expect(current).toContainText(/SW1\s*1\d\.\d mA/)
  await page.screenshot({ path: 'test-results/bench-on.png' })
  await button.click() // opening it cuts the current
  await expect(button).toHaveAttribute('aria-pressed', 'false')
  await expect(current).not.toContainText(/\d mA/)
  await page.screenshot({ path: 'test-results/bench-off.png' })
  await button.click()
  await expect(current).toContainText(/SW1\s*1\d\.\d mA/)

  const volts = page.getByRole('slider', { name: /^PS1/ })
  await volts.fill('12')
  await expect(problems).toContainText(/D1 current: .* where the limit is/)
  await expect(page.getByRole('radio', { name: '20 ms' })).toBeChecked()

  await page.reload() // the copy is saved
  await openTab(page, 'Live circuit')
  await expect(button).toHaveAttribute('aria-pressed', 'true')
  await page.getByRole('button', { name: 'Start over' }).click()
  await expect(button).toHaveAttribute('aria-pressed', 'false')
  await expect(problems).toContainText('No limits exceeded')

  // The held button is only pressed while it is held.
  const hold = page.getByRole('button', { name: /^Hold SW1/ })
  await hold.focus()
  await page.keyboard.down('Space')
  await expect(button).toHaveAttribute('aria-pressed', 'true')
  await page.keyboard.up('Space')
  await expect(button).toHaveAttribute('aria-pressed', 'false')
  await expect(current).not.toContainText(/\d mA/)
})

test('the live circuit drives a motor from controller pins', async ({ page }) => {
  await page.goto(`${BASE}/?project=motor-bench`)
  await openTab(page, 'Live circuit')
  await page.getByRole('radio', { name: 'PWM' }).or(page.getByRole('button', { name: 'PWM' })).first().click()
  await expect(page.getByRole('slider', { name: /duty$/ })).toBeVisible()
  await expect(page.getByTestId('bench')).toHaveAttribute('data-busy', 'false')
  await expect(page.getByRole('region', { name: 'Problems' })).not.toContainText('wasn’t')
  await expect(page.getByTestId('scope-A')).toContainText(/M1\s*-?[\d.]+ m?A/) // the clock runs
  await page.screenshot({ path: 'test-results/bench-motor.png' })
})

test('files download without any agent', async ({ page }) => {
  await page.goto(`${BASE}/?project=real-output`)
  await page.getByRole('button', { name: 'Download files' }).click()
  const dialog = page.getByRole('dialog')
  const saved = page.waitForEvent('download')
  await dialog.getByRole('button', { name: 'Download', exact: true }).click()
  const file = await saved
  expect(file.suggestedFilename()).toBe('real-output-files.zip')
  expect((await readFile(await file.path())).subarray(0, 2).toString()).toBe('PK')
  await expect(dialog.getByRole('status')).toContainText('The download has started.')
})

test('CAD parts, and an overlap that only happens when a joint moves', async ({ page }) => {
  await page.goto(`${BASE}/?project=real-output`)
  await openTab(page, '3D model')
  await expect.poll(() => painted(page, '[data-testid=cad-scene] canvas')).toBeGreaterThan(0.1)
  const overlaps = page.getByTestId('overlaps')
  await expect(overlaps).toContainText('with tilt at 45°')
  const label = page.getByTestId('scene-label')
  await expect(label).toHaveCount(0) // at home the parts are clear of each other
  await overlaps.getByRole('button', { name: 'Show this position' }).first().click()
  await expect(label).toHaveText(/^Overlap .* mm³$/)
})

test('a large circuit without position hints is laid out', async ({ page }) => {
  await page.goto(`${BASE}/?project=large-circuit`)
  await openTab(page, 'Schematic')
  await expect(page.locator('[data-ref=U2]')).toBeVisible()
  await expect(page.locator('[data-net="12V"] path').first()).toBeAttached()
})

test('MuJoCo runs: the small motor stalls, and gears fix it', async ({ page }) => {
  await page.goto(`${BASE}/?project=real-motion`)
  await openTab(page, 'Motion sim')
  await page.getByRole('button', { name: 'Compare runs' }).click()
  await page.getByRole('button', { name: 'Pause' }).click()
  await page.getByTestId('marker').first().click()
  const panes = page.getByTestId('motion-pane')
  const [stalled, geared] = [panes.filter({ hasText: 'Failed' }), panes.filter({ hasText: 'Passed' })]
  await expect(stalled.getByTestId('gauge-tilt_motor')).toHaveAttribute('data-over', 'true')
  await expect(stalled.getByTestId('stall-note')).toContainText('stalls at 45 deg')
  await expect(geared.getByTestId('gauge-tilt_motor')).toHaveAttribute('data-over', 'false')
  await expect.poll(() => painted(page, '[aria-label^="Motion replay"] canvas')).toBeGreaterThan(0.05)
})

test('a trade-off with scores from the catalog and a calculated load', async ({ page }) => {
  await page.goto(`${BASE}/?project=real-motion`)
  await openTab(page, 'Mechanism')
  await expect(page.getByTestId('tradeoff-card')).toHaveCount(3)
  await expect(page.getByTestId('tradeoff-card').filter({ hasText: 'Recommended' })).toHaveCount(1)
  await expect(page.getByTestId('derivation')).toContainText('=')
  await expect(page.getByTestId('radar').locator('svg polygon[fill-opacity]')).toHaveCount(3)
  await expect(page.getByTestId('radar').getByRole('rowheader')).toHaveCount(9)
  await expect(page.getByTestId('radar').getByRole('rowheader').last()).toBeInViewport({ ratio: 1 })
})
