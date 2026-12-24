// The board mode of the Circuit tab, against a real server: from a circuit to the files for a board maker.
import { execFile, execFileSync } from 'node:child_process'
import { join } from 'node:path'
import { promisify } from 'node:util'
import type { Page } from '@playwright/test'
import { expect, openTab, test } from './helpers'
import { BASE, BIN, ForgeServer, START_MS } from './server'

const run = promisify(execFile)
const kicad = (() => { try { execFileSync('kicad-cli', ['version']); return true } catch { return false } })()
let server: ForgeServer
test.beforeAll(async () => {
  test.setTimeout(START_MS + 150_000)
  server = await ForgeServer.create()
  await run(join(BIN, 'python'), [join(import.meta.dirname, 'seed_board.py')], { env: server.env })
  await server.start()
})
test.afterAll(async () => { await server?.remove() })

const tool = async (project: string, name: string, args: object) => {
  const r = await fetch(`${BASE}/api/projects/${project}/tools/${name}`, { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify(args) })
  expect(r.status, await r.clone().text()).toBe(200)
  return r.json()
}
const openBoard = async (page: Page, project: string) => {
  await page.goto(`${BASE}/?project=${project}`)
  await openTab(page, 'Circuit')
  await page.getByRole('radio', { name: 'Board', exact: true }).click()
}
const place = async (page: Page, ref: string) => (await page.locator(`[data-ref="${ref}"]`).getAttribute('data-at'))!.split(',').map(Number) as [number, number, number]

test('a circuit becomes a board that can be ordered', async ({ page }) => {
  test.setTimeout(240_000)
  await openBoard(page, 'lamp-board')
  await page.getByRole('button', { name: 'Make a board to order' }).click()
  const board = page.getByTestId('board')
  const status = page.getByTestId('board-progress')
  await expect(board).toBeVisible({ timeout: 60_000 })
  await expect(board.locator('[data-ref]')).toHaveCount(4)
  await expect(status).toContainText('No tracks yet')
  expect(await page.getByTestId('board-threads').locator('line').count()).toBeGreaterThan(3)
  await page.screenshot({ path: 'test-results/board-placed.png' })

  await page.getByRole('button', { name: 'Route', exact: true }).click()
  await expect(status).toContainText(/All \d+ connections have a track/, { timeout: 90_000 })
  await expect(page.getByTestId('board-threads').locator('line')).toHaveCount(0)
  await expect(page.getByText('Not checked since the last change')).toBeVisible()
  await page.getByRole('button', { name: 'Check', exact: true }).click()
  await expect(page.locator('[data-check=copper]')).toHaveAttribute('data-status', 'ok', { timeout: 60_000 })
  await expect(page.locator('[data-check=drc]')).toHaveAttribute('data-status', kicad ? 'ok' : 'not_checked')
  await page.screenshot({ path: 'test-results/board-checked.png' })

  if (kicad) {
    await page.getByRole('button', { name: 'Download the board' }).click()
    const saved = page.waitForEvent('download')
    await page.getByRole('button', { name: 'For a board maker (ZIP)' }).click()
    const file = await saved
    expect(file.suggestedFilename()).toBe('lamp-board-gerbers.zip')
    const names = (await run(join(BIN, 'python'), ['-m', 'zipfile', '-l', await file.path()])).stdout
    expect(names).toMatch(/F_Cu\.gtl/)
    expect(names).toMatch(/\.drl/)
    await expect(page.getByText(/Order it as: 2 layers/)).toBeVisible()
    await page.keyboard.press('Escape')
  }

  // Moving with the keyboard takes the part's tracks away and says so.
  const r1 = board.locator('[data-ref="R1"]')
  const [x, y, turn] = await place(page, 'R1')
  await r1.focus()
  await page.keyboard.press('ArrowRight')
  await page.keyboard.press('ArrowRight')
  await page.keyboard.press('Shift+ArrowDown')
  await expect(status).toContainText('have no track')
  await expect.poll(async () => (await tool('lamp-board', 'board_get', {})).parts.find((p: { ref: string }) => p.ref === 'R1')).toMatchObject({ x: Number((x + 5.08).toFixed(4)), y: Number((y + 0.635).toFixed(4)), fixed: true })
  await page.keyboard.press('r')
  await expect.poll(async () => (await place(page, 'R1'))[2]).toBe((turn + 90) % 360)

  // Dragging with the mouse; the part's card has more.
  const [dx, dy] = await place(page, 'D1')
  const box = (await board.locator('[data-ref="D1"]').boundingBox())!
  const middle = { x: box.x + box.width / 2, y: box.y + box.height / 2 }
  await page.mouse.move(middle.x, middle.y)
  await page.mouse.down()
  await page.mouse.move(middle.x - 60, middle.y - 30, { steps: 6 })
  await page.mouse.up()
  await expect.poll(async () => { const d = (await tool('lamp-board', 'board_get', {})).parts.find((p: { ref: string }) => p.ref === 'D1'); return d.x < dx && d.y < dy }).toBe(true)
  const card = page.getByRole('region', { name: 'Part D1' })
  await expect(card).toContainText('placed by hand')
  await card.getByText('Where the dimensions come from').click()
  await expect(card.getByRole('link').first()).toHaveAttribute('href', /^https:/)
  await page.screenshot({ path: 'test-results/board-part.png' })

  // More room, and everything again.
  await page.getByRole('textbox', { name: 'Board width in mm' }).fill('70')
  await page.getByRole('textbox', { name: 'Board height in mm' }).fill('50')
  await page.keyboard.press('Enter')
  await expect(board).toHaveAttribute('aria-label', /70 by 50 mm/)
  await page.getByRole('button', { name: 'Place parts again' }).click()
  await expect(page.getByTestId('board-page')).toHaveAttribute('data-busy', 'false', { timeout: 60_000 })
  await expect(page.locator('[data-severity=error]')).toHaveCount(0)

  // The circuit changes: the board says so, and takes over what is new.
  await tool('lamp-board', 'bench_open', {})
  await tool('lamp-board', 'bench_edit', { operations: [{ op: 'add', part_id: 'resistor-generic', x: 3, y: 9 }] })
  await page.getByRole('radio', { name: 'Build and try' }).click()
  await page.getByRole('radio', { name: 'Board', exact: true }).click()
  await expect(page.getByText('The circuit has changed since this board was made: Added R2')).toBeVisible()
  await page.screenshot({ path: 'test-results/board-stale.png' })
  await page.getByRole('button', { name: 'Update the board' }).click()
  await expect(board.locator('[data-ref="R2"]')).toBeVisible({ timeout: 60_000 })
  await expect(page.getByText('The circuit has changed')).toHaveCount(0)
})

test('a board that the agent made is shown, one side at a time', async ({ page }) => {
  await openBoard(page, 'traffic-light')
  const board = page.getByTestId('board')
  await expect(board.locator('[data-ref]')).toHaveCount(11)
  await expect(page.getByTestId('board-progress')).toContainText('All 20 connections have a track')
  await page.screenshot({ path: 'test-results/board-traffic.png' })
  await page.getByRole('radio', { name: 'Bottom' }).click()
  await expect(board.locator('[data-side=top]')).toHaveCount(0)
  await page.screenshot({ path: 'test-results/board-traffic-bottom.png' })
  await page.getByText('Track widths').click()
  await expect(page.getByText('worst-case load of PS1, with 1 A for U1').first()).toBeVisible()
})
