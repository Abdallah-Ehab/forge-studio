// Starting from a ready-made circuit, without any AI, against a real server.
import { expect, openTab, test } from './helpers'
import { BASE, ForgeServer, START_MS } from './server'

let server: ForgeServer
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
  await expect(page.getByTestId('about')).toContainText('SW1 at 2 s')
  await openTab(page, 'Code')
  await expect(page.locator('.cm-content')).toContainText('GREEN_TIME')
  await page.screenshot({ path: 'test-results/example-code.png' })
  // It is in the list of projects from now on.
  await page.goto(BASE)
  await expect(page.getByRole('button', { name: /^Traffic light with a button/ }).first()).toBeVisible()
})
