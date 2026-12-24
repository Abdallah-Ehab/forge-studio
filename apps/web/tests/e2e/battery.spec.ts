// How long a battery lasts, asked beside the circuit, without any AI, against a real server.
import { expect, test } from './helpers'
import { BASE, ForgeServer, START_MS } from './server'

let server: ForgeServer
test.beforeAll(async () => {
  test.setTimeout(START_MS + 30_000)
  server = await ForgeServer.create()
  await server.start()
})
test.afterAll(async () => { await server?.remove() })

test('a battery tells how long it lasts, and what sleeping would save', async ({ page }) => {
  await page.goto(BASE)
  await page.getByRole('region', { name: 'Examples' }).getByRole('button', { name: /Lamp on a battery/ }).click()
  const life = page.getByRole('region', { name: 'Battery life' })
  await life.getByRole('button', { name: 'How long will BT1 last?' }).click()
  await expect(life).toContainText('Up to 6 hours')
  await expect(life).toContainText('at 50 mA on average')
  await expect(life).toContainText('stronger than in the maker\'s tests')
  await expect(life).toContainText('Even while its chip sleeps, U1 draws about 34.5 mA')
  await page.screenshot({ path: 'test-results/battery-life.png' })

  // The library knows what this board draws asleep. (2 * 50.4 + 58 * 34.5) / 60 = 35 mA.
  await life.getByRole('button', { name: 'Add a sleeping phase' }).click()
  await expect(life.getByLabel('Current while asleep')).toHaveValue('34.5')
  await life.getByRole('button', { name: 'Calculate' }).click()
  await expect(life).toContainText('About 11 hours')
  await expect(life).toContainText('at 35 mA on average')
  await expect(life.getByRole('button', { name: 'Calculate' })).toHaveCount(0)
  await page.setViewportSize({ width: 1366, height: 768 })
  await page.screenshot({ path: 'test-results/battery-life-small.png' })
  await page.setViewportSize({ width: 1600, height: 950 })

  // A recording can say what the battery gives.
  const [{ id }] = (await (await page.request.get(`${BASE}/api/projects`)).json()) as [{ id: string }]
  const made = await page.request.post(`${BASE}/api/projects/${id}/tools/bench_record`, { data: { title: 'Lamp off', length: { value: 50, unit: 'ms' } } })
  expect(made.ok()).toBe(true)
  await life.getByLabel('Current from').selectOption({ label: 'recording: Lamp off' })
  await life.getByRole('button', { name: 'It never sleeps' }).click()
  await life.getByRole('button', { name: 'Calculate' }).click()
  await expect(life).toContainText('at 50 mA on average')
  await life.getByText('What this assumes').click()
  await page.screenshot({ path: 'test-results/battery-life-recording.png' })
  await life.getByLabel('Current from').selectOption('')

  // Another circuit needs another answer.
  await page.locator('[data-ref=D1]').click()
  await page.getByRole('button', { name: 'Delete', exact: true }).click()
  await expect(life.getByRole('button', { name: 'Calculate' })).toBeVisible()

  await life.getByRole('button', { name: 'Close the life of BT1' }).click()
  await expect(life.getByRole('button', { name: 'How long will BT1 last?' })).toBeVisible()

  // Without a battery, nobody is asked.
  await page.locator('[data-ref=BT1]').click()
  await page.getByRole('button', { name: 'Delete', exact: true }).click()
  await expect(life).toHaveCount(0)
})
