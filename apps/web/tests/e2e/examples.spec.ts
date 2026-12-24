// Starting from a ready-made circuit, without any AI, against a real server.
import { execFileSync } from 'node:child_process'
import type { Page } from '@playwright/test'
import { expect, openTab, test } from './helpers'
import { BASE, ForgeServer, START_MS } from './server'

let server: ForgeServer
const HAS_ARDUINO = (() => { try { return execFileSync('arduino-cli', ['core', 'list']).includes('arduino:avr') } catch { return false } })()
test.beforeAll(async () => {
  test.setTimeout(START_MS + 30_000)
  server = await ForgeServer.create()
  await server.start()
})
test.afterAll(async () => { await server?.remove() })

test('a ready-made circuit works at once, and says what to try', async ({ page }) => {
  await page.goto(BASE)
  const list = page.getByRole('region', { name: 'Examples' })
  await expect(list.getByRole('button')).toHaveCount(9)
  await page.screenshot({ path: 'test-results/examples.png', fullPage: true })
  await list.getByRole('button', { name: /My first light/ }).click()
  await expect(page.getByRole('tab', { name: 'Circuit' })).toHaveAttribute('aria-selected', 'true')
  await expect(page.getByTestId('about')).toContainText('Try this')
  await expect(page.locator('[data-ref=D1], [data-testid=part-D1]').first()).toBeVisible()
  await page.waitForTimeout(2500) // the circuit draws itself
  await page.screenshot({ path: 'test-results/example-light.png' })
})

test('an example with code opens in the Code tab', async ({ page }) => {
  await page.goto(BASE)
  await page.getByRole('region', { name: 'Examples' }).getByRole('button', { name: /Traffic light/ }).click()
  await expect(page.getByTestId('about')).toContainText('hold SW1')
  await openTab(page, 'Code')
  await expect(page.locator('.cm-content')).toContainText('GREEN_TIME')
  await page.screenshot({ path: 'test-results/example-code.png' })
  // It is in the list of projects from now on.
  await page.goto(BASE)
  await expect(page.getByRole('button', { name: /^Traffic light with a button/ }).first()).toBeVisible()
})

test('a part that Forge lacks is added by hand and used', async ({ page }) => {
  await page.goto(BASE)
  await page.getByRole('region', { name: 'Examples' }).getByRole('button', { name: /My first light/ }).click()
  await page.getByRole('tab', { name: 'Add parts' }).click()
  await page.getByRole('button', { name: 'Add your own part…' }).click()
  const form = page.getByRole('dialog')
  await form.getByLabel('Name', { exact: true }).fill('Blue LED')
  await form.getByLabel('It works like').selectOption({ label: '5 mm red LED' })
  await form.getByLabel('Forward voltage').fill('3,1')
  await page.screenshot({ path: 'test-results/own-part.png' })
  await form.getByRole('button', { name: 'Save and add' }).click()
  await expect(form).toHaveCount(0)
  await expect(page.locator('[data-ref=D2]')).toBeVisible()
  await page.getByRole('searchbox', { name: 'Find a part' }).fill('blue')
  await expect(page.getByRole('button', { name: /^Blue LED/ })).toContainText('Your own part')

  await page.getByRole('button', { name: 'Add your own part…' }).click()
  await form.getByLabel('Name', { exact: true }).fill('Echo sensor')
  await form.getByRole('radio', { name: /Something else/ }).check()
  await form.getByLabel('Name of pin 3').fill('TRIG')
  await page.screenshot({ path: 'test-results/own-module.png' })
  await form.getByRole('button', { name: 'Save and add' }).click()
  await expect(page.locator('[data-pin="U1.TRIG"]')).toHaveCount(1)
})

test('projects are renamed and put away, and nothing is lost', async ({ page }) => {
  await page.goto(BASE)
  await page.getByRole('region', { name: 'Examples' }).getByRole('button', { name: /Light that fades out/ }).click()
  await expect(page.getByTestId('about')).toBeVisible()
  await page.goto(BASE)
  const list = page.getByRole('list', { name: 'Projects' })
  await list.getByLabel('Options for Light that fades out').click()
  await list.getByRole('button', { name: 'Rename' }).click()
  await list.getByLabel('New name').fill('Bedroom lamp')
  await list.getByRole('button', { name: 'Save' }).click()
  await expect(list.getByRole('button', { name: /^Bedroom lamp/ })).toBeVisible()
  await list.getByLabel('Options for Bedroom lamp').click()
  await page.screenshot({ path: 'test-results/project-menu.png' })
  await list.getByRole('button', { name: 'Put away' }).click()
  await expect(list.getByRole('button', { name: /^Bedroom lamp/ })).toHaveCount(0)
  await page.getByRole('button', { name: /Projects that you put away \(1\)/ }).click()
  await list.getByLabel('Options for Bedroom lamp').click()
  await list.getByRole('button', { name: 'Take it out again' }).click()
  await expect(page.getByRole('button', { name: /put away/ })).toHaveCount(0)
  await list.getByRole('button', { name: /^Bedroom lamp/ }).click()
  await expect(page.getByRole('heading', { name: 'Bedroom lamp' })).toBeVisible()
})

test.describe('live code', () => {
  test.skip(!HAS_ARDUINO, 'arduino-cli isn’t installed')
  /** What the page gets from the server: the last value of a channel. */
  const follow = (page: Page) => {
    let channels: string[] = []
    let last: number[] = []
    page.on('response', async (r) => {
      if (/firmware_live_start$/.test(r.url())) channels = ((await r.json().catch(() => null)) as { channels: string[] } | null)?.channels ?? []
      if (!/firmware_live_step$/.test(r.url())) return
      const bytes = Buffer.from(((await r.json().catch(() => null)) as { samples: string } | null)?.samples ?? '', 'base64')
      const rows = new Float32Array(bytes.buffer.slice(bytes.byteOffset, bytes.byteOffset + bytes.length))
      if (rows.length) last = [...rows.slice(-channels.length)]
    })
    return (channel: string) => last[channels.indexOf(channel)] ?? 0
  }

  test('code runs live in the circuit, and a button changes what it does', async ({ page }) => {
    const amps = follow(page)
    await page.goto(BASE)
    await page.getByRole('region', { name: 'Examples' }).getByRole('button', { name: /Traffic light/ }).click()
    await page.getByRole('button', { name: 'Live with code' }).click()
    const panel = page.getByRole('region', { name: 'Running code' })
    await expect(panel).toContainText('The code of U1 is running')
    // The pins belong to the code now, and only the button is left to press.
    await expect(page.getByText('D11 (PIN11)')).toHaveCount(0)
    await expect.poll(() => amps('I(D3)'), { timeout: 20_000 }).toBeGreaterThan(0.005)
    await page.screenshot({ path: 'test-results/live-code.png' })
    await page.getByRole('switch', { name: /^SW1/ }).click()
    await expect.poll(() => amps('I(D2)'), { timeout: 5000 }).toBeGreaterThan(0.005) // yellow, long before its time
    await page.getByRole('switch', { name: /^SW1/ }).click()
    await expect.poll(() => amps('I(D1)'), { timeout: 8000 }).toBeGreaterThan(0.005)
    await page.getByRole('button', { name: 'Stop live' }).click()
    await expect(panel).toHaveCount(0)
    await expect(page.getByTestId('bench')).toBeVisible()
  })

  test('a display and Serial work live, from the Code tab', async ({ page }) => {
    await page.goto(BASE)
    await page.getByRole('region', { name: 'Examples' }).getByRole('button', { name: /Weather station/ }).click()
    await openTab(page, 'Code')
    await page.getByRole('button', { name: 'Run live' }).click()
    const serial = page.getByTestId('live-serial')
    await expect(serial).toContainText('25.00 C', { timeout: 20_000 })
    await page.getByRole('textbox', { name: 'Text for the code' }).fill('f')
    await page.getByRole('region', { name: 'Running code' }).getByRole('button', { name: 'Send' }).click()
    await expect(serial).toContainText('77.00 F', { timeout: 10_000 })
    await expect.poll(() => page.getByRole('img', { name: /^DS1/ }).getAttribute('data-lit').then(Number)).toBeGreaterThan(50)
    await page.screenshot({ path: 'test-results/live-display.png' })
  })
})
