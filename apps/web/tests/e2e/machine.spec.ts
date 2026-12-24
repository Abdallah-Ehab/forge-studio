// The whole machine live: Arduino code, circuit and 3D model move together while the user presses a button.
import { execFile, execFileSync } from 'node:child_process'
import { join } from 'node:path'
import { promisify } from 'node:util'
import { expect, openTab, painted, test } from './helpers'
import { BASE, BIN, ForgeServer, START_MS } from './server'

let server: ForgeServer
test.beforeAll(async () => {
  test.setTimeout(START_MS + 120_000)
  server = await ForgeServer.create()
  await promisify(execFile)(join(BIN, 'python'), [join(import.meta.dirname, 'seed_machine.py')], { env: server.env })
  await server.start()
})
test.afterAll(async () => { await server?.remove() })

const compiler = (() => { try { return execFileSync('arduino-cli', ['core', 'list']).toString().includes('arduino:avr') } catch { return false } })()
const position = async (page: import('@playwright/test').Page) => Number((await page.getByTestId('joint-slide').innerText()).match(/(-?[\d.]+) mm/)![1])
const open = async (page: import('@playwright/test').Page) => {
  await page.goto(`${BASE}/?project=sliding-gate`)
  await openTab(page, 'Motion sim')
  await page.getByRole('radio', { name: 'Live' }).click()
  await expect(page.getByTestId('link-SW2')).toContainText('pressed when slide is above 115 mm')
}

test('pins by hand move the gate against its end stop, and a link is made in the page', async ({ page }) => {
  test.setTimeout(120_000)
  await open(page)
  await page.getByRole('radio', { name: 'Pins by hand' }).click()
  const box = page.getByTestId('machine')
  await page.getByRole('button', { name: 'Start' }).click()
  await expect(box).toHaveAttribute('data-running', 'yes')
  await expect(page.getByTestId('machine-clock')).toContainText(/real time/i)
  await expect(page.getByTestId('link-SW3')).toHaveAttribute('data-pressed', 'true') // closed
  await page.getByRole('radiogroup', { name: 'U1 D10 (CLOSE)' }).getByRole('radio', { name: 'Low' }).click()
  await page.getByRole('radiogroup', { name: 'U1 D9 (OPEN)' }).getByRole('radio', { name: 'High' }).click()
  await expect.poll(() => position(page), { timeout: 60_000 }).toBeGreaterThan(20)
  await expect(page.getByTestId('link-SW3')).toHaveAttribute('data-pressed', 'false')
  await expect.poll(() => position(page), { timeout: 60_000 }).toBe(120)
  await expect(page.getByTestId('link-SW2')).toHaveAttribute('data-pressed', 'true')
  await expect(box).toContainText('slide ran into its end stop')
  await page.screenshot({ path: 'test-results/machine-hand.png' })
  await page.getByRole('button', { name: 'Stop' }).click()
  await expect(box).toHaveAttribute('data-running', 'no')

  await page.getByRole('button', { name: 'Remove the link of SW2' }).click()
  await expect(page.getByTestId('link-SW2')).toHaveCount(0)
  await page.getByRole('button', { name: 'Link a switch or sensor' }).click()
  const form = page.getByRole('form', { name: 'New link' })
  await form.getByLabel('Part').selectOption('SW2')
  await form.getByLabel('Joint').selectOption('slide')
  await form.getByLabel('Position').fill('115')
  await form.getByRole('button', { name: 'Save' }).click()
  await expect(page.getByTestId('link-SW2')).toContainText('pressed when slide is above 115 mm')
})

test('the button opens the gate, and its end switch stops it', async ({ page }) => {
  test.skip(!compiler, 'arduino-cli with arduino:avr is missing')
  test.setTimeout(150_000)
  await open(page)
  await page.getByRole('button', { name: 'Start' }).click()
  await expect(page.getByTestId('live-serial')).toContainText('ready', { timeout: 40_000 })
  const button = page.getByRole('switch', { name: /SW1/ })
  await button.click()
  await expect(page.getByTestId('live-serial')).toContainText('opening', { timeout: 40_000 })
  await button.click()
  await expect.poll(() => position(page), { timeout: 60_000 }).toBeGreaterThan(40)
  expect(await painted(page, 'canvas')).toBeGreaterThan(0.02)
  await page.screenshot({ path: 'test-results/machine-code.png' })
  await expect(page.getByTestId('live-serial')).toContainText(/opening\s+open\s/, { timeout: 60_000 })
  await expect(page.getByTestId('link-SW2')).toHaveAttribute('data-pressed', 'true')
  await page.waitForTimeout(1500)
  expect(await position(page)).toBeLessThan(118)
  await openTab(page, '3D model') // leaving the tab ends the run
  await expect(page.getByTestId('machine')).toHaveCount(0) // back before the other tab has loaded isn't leaving
  await openTab(page, 'Motion sim')
  await expect(page.getByTestId('machine')).toHaveAttribute('data-running', 'no')
})

test('a run that the agent made is replayed under Recordings', async ({ page }) => {
  const pin = (name: string, level: string) => ({ control: `U1.${name}`, value: { level } })
  const body = { use_code: false, length: { value: 0.8, unit: 's' }, before: [pin('D9', 'high'), pin('D10', 'low')], title: 'Full speed' }
  const answer = await fetch(`${BASE}/api/projects/sliding-gate/tools/machine_run`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })
  expect(answer.status).toBe(200)
  await page.goto(`${BASE}/?project=sliding-gate`)
  await openTab(page, 'Motion sim')
  await expect(page.getByTestId('gauge-gate-motor')).toContainText('Applied')
  await expect(page.getByRole('combobox', { name: 'Run' })).toContainText('Full speed (your draft)')
  await expect(page.getByText('1 s here is 1.0 s')).toBeVisible()
  await page.waitForTimeout(1000)
  await page.screenshot({ path: 'test-results/machine-recording.png' })
})
