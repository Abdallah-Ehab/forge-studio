// Asking an AI about the circuit draft: with the built-in agent (scripted), and with an agent in another program.
import { execFile } from 'node:child_process'
import { join } from 'node:path'
import { promisify } from 'node:util'
import { expect, openCircuit, test } from './helpers'
import { BASE, BIN, ForgeServer, START_MS } from './server'

let server: ForgeServer
const serve = async (scripted: boolean) => {
  server = await ForgeServer.create()
  if (scripted) server.env.FORGE_E2E_AGENT = 'assess'
  await promisify(execFile)(join(BIN, 'python'), [join(import.meta.dirname, 'seed_parts.py')], { env: server.env })
  await server.start()
}
test.beforeEach(() => { test.setTimeout(START_MS + 90_000) })
test.afterEach(async () => { await server?.remove() })

test('the built-in agent assesses the draft and leaves it as it is', async ({ page }) => {
  await serve(true)
  await page.goto(`${BASE}/?project=lamp-draft`)
  await openCircuit(page)
  await expect(page.getByTestId('agent-status')).toHaveText('The agent is ready')
  const draft = page.getByRole('region', { name: 'Draft' })
  await expect(draft).toContainText('aren’t in the design yet')
  await page.getByRole('button', { name: 'Ask the AI to assess' }).click()
  const log = page.getByRole('log', { name: 'Activity' })
  await expect(log).toContainText('Assess my circuit draft.')
  await expect(log).toContainText(/Wrong: .*D1 current: .* where the limit is .*You changed: R1/s, { timeout: 40_000 })
  await expect(draft).toContainText('aren’t in the design yet') // still a draft
  await expect(page.locator('[data-ref=SW1]')).toHaveAttribute('aria-pressed', 'false')
  await page.screenshot({ path: 'test-results/assess-built-in.png' })
})

test('without a built-in agent there is a text to copy', async ({ page, context }) => {
  await context.grantPermissions(['clipboard-read', 'clipboard-write'])
  await serve(false)
  await page.goto(`${BASE}/?project=lamp-draft`)
  await openCircuit(page)
  await page.getByRole('button', { name: 'Ask the AI to assess' }).click()
  const dialog = page.getByRole('dialog', { name: 'Ask your AI' })
  await expect(dialog.getByRole('textbox')).toHaveValue(/Forge project `lamp-draft`.*bench_open, bench_compare and bench_simulate/)
  await dialog.getByRole('button', { name: 'Copy the text' }).click()
  await expect(dialog.getByRole('status')).toHaveText('Copied')
  expect(await page.evaluate(() => navigator.clipboard.readText())).toContain('Assess my circuit draft in the Forge project')
  await page.screenshot({ path: 'test-results/assess-copy.png' })
  await dialog.getByRole('button', { name: 'Close' }).click()
  await expect(dialog).toHaveCount(0)
  await expect(page.getByRole('log', { name: 'Activity' })).not.toContainText('Assess my circuit draft') // nothing was sent
})
