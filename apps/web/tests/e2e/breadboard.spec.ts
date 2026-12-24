// The breadboard mode of the Circuit tab, against a real server: from a circuit to steps that a beginner can follow.
import { execFile } from 'node:child_process'
import { readFile } from 'node:fs/promises'
import { join } from 'node:path'
import { promisify } from 'node:util'
import type { Page } from '@playwright/test'
import { expect, openTab, test } from './helpers'
import { BASE, BIN, ForgeServer, START_MS } from './server'

let server: ForgeServer
test.beforeAll(async () => {
  test.setTimeout(START_MS + 90_000)
  server = await ForgeServer.create()
  await promisify(execFile)(join(BIN, 'python'), [join(import.meta.dirname, 'seed_breadboard.py')], { env: server.env })
  await server.start()
})
test.afterAll(async () => { await server?.remove() })

const tool = async (project: string, name: string, args: object) => {
  const r = await fetch(`${BASE}/api/projects/${project}/tools/${name}`, { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify(args) })
  expect(r.status, await r.clone().text()).toBe(200)
  return r.json()
}
const open = async (page: Page, project: string) => {
  await page.goto(`${BASE}/?project=${project}`)
  await openTab(page, 'Circuit')
  await page.getByRole('radio', { name: 'Breadboard', exact: true }).click()
}
interface Leg { pin: string; hole: { name: string } }

test('from a circuit to a breadboard, step by step', async ({ page }) => {
  test.setTimeout(120_000)
  await open(page, 'first-light')
  await page.getByRole('button', { name: 'Plan the breadboard' }).click()
  const board = page.getByTestId('breadboard')
  await expect(board.locator('svg.bb')).toBeVisible({ timeout: 40_000 })
  await expect(board.locator('.bb-hole')).toHaveCount(400)
  await expect(board.locator('[data-ring]')).toHaveCount(4)
  const steps = page.getByTestId('breadboard-step')
  await expect(steps).toHaveCount(7)
  await expect(steps.first()).toContainText('Its rings are red, red, brown, gold.')
  await expect(steps.last()).toContainText('plus rail')
  await expect(page.getByText(/Compared with the circuit.*all 4 connections are there/)).toBeVisible()
  await page.screenshot({ path: 'test-results/breadboard.png' })

  // Pointing at a step lights up its holes, and so does the keyboard.
  await steps.first().hover()
  await expect(board.locator('.bb-ring')).toHaveCount(2)
  await expect(board.locator('.bb-item.bb-lit')).toHaveAttribute('data-ref', 'R1')
  await steps.nth(1).getByRole('checkbox').focus()
  await expect(board.locator('.bb-ring')).toHaveCount(4) // the legs of the button
  await page.screenshot({ path: 'test-results/breadboard-lit.png' })

  // A click on a hole says what is in it and what it is connected with.
  const { plan } = await tool('first-light', 'breadboard_get', {})
  const led = plan.parts.find((p: { ref: string }) => p.ref === 'D1')
  const a = led.legs.find((l: Leg) => l.pin === 'A').hole.name as string
  await board.locator(`[data-hole="1:e${a.slice(1)}"]`).click()
  const hole = page.getByRole('region', { name: 'This hole' })
  await expect(hole).toContainText(`Hole e${a.slice(1)}`)
  await expect(hole).toContainText('D1, pin A')
  await expect(board.locator('.bb-near')).toHaveCount(4)
  await page.screenshot({ path: 'test-results/breadboard-hole.png' })
  // A click on a part finds its step.
  await board.locator('[data-ref="D1"]').click()
  await expect(page.locator('[data-testid=breadboard-step][data-lit=true]')).toContainText('D1')
  await expect(hole).toHaveCount(0)

  // One thing at a time.
  await page.getByRole('button', { name: 'One step at a time' }).click()
  const now = page.getByRole('region', { name: 'This step' })
  await expect(now).toContainText('Step 1 of 7')
  await expect(board.locator('.bb-item:visible')).toHaveCount(1)
  for (let n = 2; n <= 4; n++) {
    await now.getByRole('button', { name: 'Done, next step' }).click()
    await expect(now).toContainText(`Step ${n} of 7`)
    await expect(board.locator('.bb-item:visible')).toHaveCount(n)
  }
  await page.screenshot({ path: 'test-results/breadboard-step.png' })
  await now.getByRole('button', { name: 'Show everything' }).click()
  await expect(page.getByTestId('breadboard-progress')).toHaveText('3 of 7 steps done')
  await page.reload()
  await openTab(page, 'Circuit')
  await page.getByRole('radio', { name: 'Breadboard', exact: true }).click()
  await expect(page.getByTestId('breadboard-progress')).toHaveText('3 of 7 steps done')

  const saved = page.waitForEvent('download')
  await page.getByRole('button', { name: 'Download as a page to print' }).click()
  const html = await readFile(await (await saved).path(), 'utf8')
  expect(html).toContain('<svg')
  expect(html).toContain('Its rings are red, red, brown, gold.')

  // The circuit changes, and the plan says so.
  await tool('first-light', 'bench_open', {})
  await tool('first-light', 'bench_edit', { operations: [{ op: 'add', part_id: 'resistor-generic', x: 3, y: 9 }] })
  await page.getByRole('radio', { name: 'Build and try' }).click()
  await page.getByRole('radio', { name: 'Breadboard', exact: true }).click()
  await expect(page.getByText('The circuit has changed since this plan was made: Added R2')).toBeVisible()
  await expect(page.getByRole('button', { name: 'Download as a page to print' })).toBeDisabled()
  await page.getByRole('button', { name: 'Plan it again' }).click()
  await expect(board.locator('[data-ref="R2"]')).toBeVisible({ timeout: 40_000 })
  await page.getByRole('combobox', { name: 'Size of the breadboard' }).selectOption('full')
  await expect(board.locator('.bb-hole')).toHaveCount(830, { timeout: 40_000 })
})

test('the build guide shows the breadboard instead of the list of wires', async ({ page }) => {
  await open(page, 'traffic-light')
  await expect(page.getByTestId('breadboard').locator('[data-led]')).toHaveCount(3)
  const inView = await page.getByTestId('breadboard').evaluate((box) => box.scrollHeight <= box.clientHeight + 1 && box.scrollWidth <= box.clientWidth + 1)
  expect(inView, 'all of the breadboard is in view').toBe(true)
  await page.screenshot({ path: 'test-results/breadboard-nano.png' })
  await openTab(page, 'Build guide')
  const section = page.getByRole('region', { name: 'Build the circuit on a breadboard' })
  const steps = section.getByTestId('breadboard-step')
  await expect(steps.first()).toContainText('Arduino Nano', { timeout: 40_000 })
  await expect(section.locator('svg.bb')).toBeVisible()
  await steps.first().getByRole('checkbox').check()
  await expect(page.getByTestId('build-progress')).toContainText('1 of')
  await section.scrollIntoViewIfNeeded()
  await page.screenshot({ path: 'test-results/breadboard-guide.png' })
  await page.getByRole('radio', { name: 'List of wires' }).click()
  await expect(page.getByTestId('build-wire')).toHaveCount(11)
  await expect(page.getByTestId('breadboard-step')).toHaveCount(0)
  // The tick is also there in the Circuit tab.
  await openTab(page, 'Circuit')
  await expect(page.getByTestId('breadboard-progress')).toContainText('1 of')
})

test('sensors of a starter kit stand on the breadboard', async ({ page }) => {
  for (const [project, ref, words] of [
    ['parking-sensor', 'U2', 'The two round eyes look away from the breadboard'],
    ['night-light', 'R1', 'either way round'],
    ['lcd-thermometer', 'U2', 'The side with the slots looks away from the breadboard'],
  ] as const) {
    await open(page, project)
    const part = page.getByTestId('breadboard').locator(`.bb-item[data-ref="${ref}"]`)
    await expect(part).toBeVisible()
    await part.press('Enter')
    await expect(page.locator('[data-testid=breadboard-step][data-lit=true]')).toContainText(words)
    await part.press('Escape')
    await page.screenshot({ path: `test-results/breadboard-${project}.png` })
  }
})
