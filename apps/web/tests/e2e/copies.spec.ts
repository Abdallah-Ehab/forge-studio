import { writeFile } from 'node:fs/promises'
import { expect, openTab, painted, test } from './helpers'
import { BASE, ForgeServer, START_MS } from './server'

let server: ForgeServer
test.beforeAll(async () => {
  test.setTimeout(START_MS + 30_000)
  server = await ForgeServer.create()
  await server.start()
})
test.afterAll(async () => { await server?.remove() })

const post = async (path: string, body: object) => {
  const res = await fetch(`${BASE}/api/projects${path}`, { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify(body) })
  if (!res.ok) throw new Error(await res.text())
  return res.json()
}

test('a project is copied, saved as a file and opened again, without its approvals', async ({ page }, info) => {
  test.setTimeout(120_000)
  await post('', { name: 'Shelf' })
  await post('/shelf/start-by-hand', { kind: 'mechanical', largest: { value: 200, unit: 'mm' } })
  await post('/shelf/tools/cad_create_part', { part_id: 'plate', name: 'Wall plate', generator: 'box' })
  await post('/shelf/tools/assembly_add_part', { id: 'plate', part_id: 'plate' })

  await page.goto(BASE)
  const list = page.getByRole('list', { name: 'Projects' })
  const notice = page.getByRole('status')
  await list.getByLabel('Options for Shelf').click()
  await page.screenshot({ path: 'test-results/copies-menu.png' })
  await list.getByRole('button', { name: 'Make a copy' }).click()
  await expect(notice).toContainText('“Shelf (copy)” is ready')
  await expect(notice).toContainText('out of date until you approve them again')
  await expect(list.getByRole('button', { name: /^Shelf \(copy\)/ })).toBeVisible()
  await page.screenshot({ path: 'test-results/copies-1600.png' })
  await page.setViewportSize({ width: 1366, height: 768 })
  await page.screenshot({ path: 'test-results/copies-1366.png' })
  await page.setViewportSize({ width: 1600, height: 950 })
  await notice.getByRole('button', { name: 'Open it' }).click()
  await expect(page.getByRole('heading', { name: 'Shelf (copy)' })).toBeVisible()
  await expect(page.getByText('out of date').first()).toBeVisible()
  await openTab(page, '3D model')
  await expect(page.getByRole('list', { name: 'Parts' }).getByRole('button', { name: 'Wall plate' })).toBeVisible()
  await expect.poll(() => painted(page, '[data-testid=cad-scene] canvas')).toBeGreaterThan(0.02)
  await page.screenshot({ path: 'test-results/copies-opened.png' })
  // Without an agent too, the user approves the concept again and goes on.
  await expect(page.getByRole('button', { name: 'Add a part…' })).toHaveCount(0)
  await page.getByRole('button', { name: 'Go on without an agent' }).click()
  await expect(page.getByRole('button', { name: 'Add a part…' })).toBeVisible()

  await page.goto(BASE)
  await list.getByLabel('Options for Shelf', { exact: true }).click()
  const started = page.waitForEvent('download')
  await list.getByRole('button', { name: 'Save as a file' }).click()
  const download = await started
  expect(download.suggestedFilename()).toBe('shelf.forge')
  await expect(notice).toContainText('aren’t in the file')
  const file = info.outputPath('shelf.forge')
  await download.saveAs(file)
  await page.getByLabel('Open a project file').setInputFiles(file)
  await expect(notice).toContainText('“Shelf (2)” is ready')
  await expect(list.getByRole('button', { name: /^Shelf \(2\)/ })).toBeVisible()
})

test('the copy of a circuit can be changed without an agent', async ({ page }) => {
  const { id } = (await (await fetch(`${BASE}/api/examples/first-light`, { method: 'POST' })).json()) as { id: string }
  await post(`/${id}/start-by-hand`, { kind: 'circuit' })
  await post(`/${id}/tools/bench_apply`, {})
  const copy = ((await post(`/${id}/copy`, {})) as { project: { id: string } }).project.id
  await post(`/${copy}/tools/bench_edit`, { operations: [{ op: 'remove', ref: 'D1' }] })
  await page.goto(`${BASE}/?project=${copy}`)
  await openTab(page, 'Circuit')
  const draft = page.getByRole('region', { name: 'Draft' })
  await expect(draft.getByRole('button', { name: 'Use as the design' })).toBeDisabled()
  await draft.getByRole('button', { name: 'Go on without an agent' }).click()
  await draft.getByRole('button', { name: 'Use as the design' }).click()
  await expect(page.getByText('Your draft is now the design.')).toBeVisible()
})

test.describe('a wrong file', () => {
  test.use({ allowErrors: [/422/] })
  test('is refused in plain words', async ({ page }, info) => {
    await page.goto(BASE)
    const file = info.outputPath('holiday.forge')
    await writeFile(file, 'not a project')
    await page.getByLabel('Open a project file').setInputFiles(file)
    await expect(page.getByRole('alert')).toHaveText('this is not a Forge project file')
  })
})
