// The print page on the pan-tilt example's parts, and the agent's questions, against a real server.
import { execFile } from 'node:child_process'
import { readFile } from 'node:fs/promises'
import { join } from 'node:path'
import { promisify } from 'node:util'
import { expect, openTab, test } from './helpers'
import { BASE, BIN, ForgeServer, START_MS } from './server'

const run = promisify(execFile)
let server: ForgeServer
test.beforeAll(async () => {
  test.setTimeout(START_MS + 150_000)
  server = await ForgeServer.create()
  await run(join(BIN, 'python'), [join(import.meta.dirname, 'seed.py')], { env: server.env })
  await server.start()
})
test.afterAll(async () => { await server?.remove() })

const tool = async (project: string, name: string, args: object) => {
  const r = await fetch(`${BASE}/api/projects/${project}/tools/${name}`, { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify(args) })
  expect(r.status, await r.clone().text()).toBe(200)
  return r.json()
}

test('parts are checked for the chosen printer and downloaded', async ({ page }) => {
  await page.goto(`${BASE}/?project=real-output`)
  await openTab(page, 'Print')
  const view = page.getByTestId('print-page')
  const parts = page.getByRole('region', { name: 'Parts to print' })
  const ready = () => expect(view).toHaveAttribute('data-busy', 'false', { timeout: 60_000 })
  await expect(view).toBeVisible({ timeout: 60_000 })
  await ready()
  // Nothing is assumed.
  await expect(parts.locator('[data-check=bed][data-status=not_checked]').first()).toBeVisible()
  await expect(parts.locator('[data-check=bed]:not([data-status=not_checked])')).toHaveCount(0)
  await page.screenshot({ path: 'test-results/print-empty.png' })

  await page.getByRole('combobox', { name: 'Printer', exact: true }).selectOption('prusa-mk4s')
  await page.getByRole('combobox', { name: 'Material', exact: true }).selectOption('pla')
  await expect(parts.locator('[data-status=not_checked]')).toHaveCount(0, { timeout: 60_000 })
  await ready()
  await expect(parts.locator('[data-check=bed]:not([data-status=ok])')).toHaveCount(0)
  await expect(page.getByTestId('print-total')).toContainText(/at most \d+ g/)
  await parts.getByRole('listitem').first().scrollIntoViewIfNeeded()
  await page.getByText('unverified', { exact: false }).first().click()
  await expect(page.getByText('www.prusa3d.com')).toBeVisible()
  await page.screenshot({ path: 'test-results/print.png' })

  // The parts are laid out on the bed, with a file for the slicer. Another choice makes the layout old.
  const bed = page.getByRole('region', { name: 'On the bed' })
  await bed.getByRole('button', { name: 'Arrange the ticked parts' }).click()
  await expect(bed.getByTestId('bed').first()).toBeVisible({ timeout: 60_000 })
  await bed.scrollIntoViewIfNeeded()
  await page.screenshot({ path: 'test-results/print-bed.png' })
  const made = page.waitForEvent('download')
  await bed.getByRole('button', { name: 'Download print 1 as 3MF' }).click()
  expect((await made).suggestedFilename()).toBe('bed-pla-1.3mf')
  await parts.getByRole('checkbox').first().uncheck()
  await expect(bed.getByTestId('bed')).toHaveCount(0)
  await parts.getByRole('checkbox').first().check()

  // A smaller printer and a material that needs thicker walls change the results.
  await page.getByRole('button', { name: 'Add printer…' }).click()
  const form = page.getByRole('dialog')
  await form.getByLabel('Name').fill('Tiny')
  for (const [label, value] of [['Bed width', '40'], ['Bed depth', '40'], ['Tallest print', '40'], ['Nozzle', '0,4'], ['Layer height', '0.2']] as const) await form.getByLabel(label).fill(value)
  await page.screenshot({ path: 'test-results/print-form.png' })
  await form.getByRole('button', { name: 'Save' }).click()
  await expect(form).toHaveCount(0)
  await expect(parts.locator('[data-check=bed][data-status=problem]').first()).toContainText('Too large for the Tiny', { timeout: 60_000 })
  await page.getByRole('button', { name: 'Add material…' }).click()
  await form.getByLabel('Name').fill('Weak')
  await form.getByLabel('Kind of plastic').fill('pla')
  for (const [label, value] of [['Thinnest wall', '9'], ['Gap between', '0.5'], ['Density', '1.2'], ['Steepest overhang', '45']] as const) await form.getByLabel(label).fill(value)
  await form.getByRole('button', { name: 'Save' }).click()
  await expect(parts.locator('[data-check=wall][data-status=problem]').first()).toContainText('Too thin', { timeout: 60_000 })
  await ready()
  await page.screenshot({ path: 'test-results/print-problems.png' })

  // Tick some, and download them together or alone.
  const boxes = parts.getByRole('checkbox')
  const count = await boxes.count()
  expect(count).toBeGreaterThan(2)
  for (let i = 2; i < count; i++) await boxes.nth(i).uncheck()
  await expect(page.getByTestId('print-total')).toContainText(`2 of ${count} parts ticked`)
  let saved = page.waitForEvent('download')
  await page.getByRole('button', { name: 'Download ticked parts (ZIP)' }).click()
  const names = (await run(join(BIN, 'python'), ['-m', 'zipfile', '-l', await (await saved).path()])).stdout
  expect(names.match(/print\/\S+\.stl/g)).toHaveLength(2)
  saved = page.waitForEvent('download')
  await parts.getByRole('button', { name: /^Download .* as STL$/ }).first().click()
  const file = await saved
  expect(file.suggestedFilename()).toMatch(/\.stl$/)
  expect((await readFile(await file.path())).length).toBeGreaterThan(84)

  // What is bought can be corrected.
  await parts.getByRole('button', { name: /^Buy / }).first().click()
  await expect(parts.getByRole('checkbox')).toHaveCount(count - 1, { timeout: 60_000 })
})

test('the agent asks a question, and the answer approves nothing', async ({ page }) => {
  await page.goto(`${BASE}/?project=only-a-circuit`) // its approval is waiting at the same time
  await expect(page.getByTestId('question-card')).toHaveCount(0)
  const ask = {
    text: 'Which printer do you have?', context: 'The arm is 230 mm long.',
    options: [
      { id: 'small', title: 'Up to 220 mm', summary: 'Most home printers', pros: ['No new printer needed'], cons: ['The arm gets shorter'] },
      { id: 'large', title: 'Larger than 220 mm', pros: ['The arm stays as it is'], cons: [] },
    ],
    recommended_option_id: 'small', recommendation: 'A shorter arm is also stiffer.',
  }
  const { question } = await tool('only-a-circuit', 'question_ask', ask)
  await tool('only-a-circuit', 'question_ask', { ...ask, text: 'And which plastic?' })
  const card = page.getByTestId('question-card')
  await expect(card).toContainText('Which printer do you have?')
  await expect(card).toContainText('has 1 more question')
  await expect(card.getByRole('button', { name: 'Send answer' })).toBeDisabled()
  await page.waitForTimeout(700) // the card slides in
  await page.screenshot({ path: 'test-results/question.png' })
  await card.getByRole('radio', { name: /Larger than/ }).check()
  await card.getByRole('textbox').fill('300 mm')
  await card.getByRole('button', { name: 'Send answer' }).click()
  await expect(card).toContainText('And which plastic?')
  await expect(page.getByText('You answered: Larger than 220 mm, “300 mm”')).toBeVisible()
  const saved = await tool('only-a-circuit', 'question_list', { status: 'answered' })
  expect(saved.questions).toMatchObject([{ id: question.id, answer: { option_id: 'large', text: '300 mm', actor: 'user' } }])
  const project = await (await fetch(`${BASE}/api/projects/only-a-circuit`)).json()
  expect([project.stage, project.approved_gates]).toEqual(['AWAITING_APPROVAL', {}])

  // Once it is approved as only a circuit, there is nothing to print.
  await page.getByRole('button', { name: 'Approve concept' }).click()
  await expect(page.getByRole('tab', { name: 'Print', exact: true })).toHaveCount(0)
})

test('the build guide shows every step and wire, and keeps the ticks', async ({ page }) => {
  await page.goto(`${BASE}/?project=real-output`)
  await openTab(page, 'Build guide')
  const view = page.getByTestId('build-page')
  await expect(view).toBeVisible({ timeout: 90_000 })
  const steps = view.getByTestId('build-step')
  expect(await steps.count()).toBeGreaterThan(8)
  await expect(steps.nth(1)).toContainText('4 ×')
  await expect.poll(() => steps.nth(1).getByRole('img').evaluate((i: HTMLImageElement) => i.naturalWidth)).toBe(640)
  expect(await view.getByTestId('build-wire').count()).toBeGreaterThan(5)
  await page.screenshot({ path: 'test-results/build-top.png' })
  await steps.nth(2).scrollIntoViewIfNeeded()
  await page.screenshot({ path: 'test-results/build-steps.png' })
  await view.getByTestId('build-wire').nth(3).scrollIntoViewIfNeeded()
  await page.screenshot({ path: 'test-results/build-wires.png' })
  await steps.first().getByRole('checkbox').check()
  await expect(page.getByTestId('build-progress')).toContainText(/^1 of \d+ done/)
  const saved = page.waitForEvent('download')
  await view.getByRole('button', { name: 'Download as a page to print' }).click()
  expect(await readFile(await (await saved).path(), 'utf8')).toContain('data:image/png;base64')
  await page.reload()
  await openTab(page, 'Build guide')
  await expect(steps.first().getByRole('checkbox')).toBeChecked({ timeout: 60_000 })
})
