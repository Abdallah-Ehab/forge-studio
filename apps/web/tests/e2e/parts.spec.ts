// Changing parts in the 3D tab, against a real server and real geometry.
import { execFile } from 'node:child_process'
import { join } from 'node:path'
import { promisify } from 'node:util'
import { type Page } from '@playwright/test'
import { expect, openTab, painted, test } from './helpers'
import { Agent } from './agent'
import { BASE, BIN, ForgeServer, START_MS } from './server'

let server: ForgeServer
test.beforeAll(async () => {
  test.setTimeout(START_MS + 90_000)
  server = await ForgeServer.create()
  await promisify(execFile)(join(BIN, 'python'), [join(import.meta.dirname, 'seed_parts.py'), 'Plates', 'Finished', 'Versions', 'Pointing', 'Splitting', 'Strength'], { env: server.env })
  await server.start()
})
test.afterAll(async () => { await server?.remove() })

const open = async (page: Page, project: string, part: string) => {
  await page.goto(`${BASE}/?project=${project}`)
  await page.getByLabel('Effects', { exact: true }).selectOption('none')
  await openTab(page, '3D model')
  await expect.poll(() => painted(page, '[data-testid=cad-scene] canvas')).toBeGreaterThan(0.02)
  await page.getByRole('list', { name: 'Parts' }).getByRole('button', { name: part }).click()
}
/** The size that the 3D view measures at the selected part, and the picture of it. */
const measured = async (page: Page) => (await page.getByTestId('scene-label').allTextContents()).join(' ')

test.describe('dimensions', () => {
  test.use({ allowErrors: [/status of 422/] })
  test('a dimension changes the part, and a bad one is refused', async ({ page }) => {
    await open(page, 'plates', 'Side plate (left)')
    await page.getByRole('button', { name: 'Dimensions' }).click()
    await expect.poll(() => measured(page)).toMatch(/80/)
    const form = page.getByRole('form', { name: 'Dimensions of Side plate' })
    const length = form.getByLabel('Length')
    await expect(length).toHaveValue('80')
    const canvas = page.locator('[data-testid=cad-scene] canvas')
    const before = await canvas.screenshot()
    await length.fill('140')
    await expect(form).toContainText('used 2 times')
    await page.screenshot({ path: 'test-results/dimensions-editing.png' })
    await form.getByRole('button', { name: 'Change the part' }).click()
    await expect(form.getByRole('status')).toContainText('Earlier checks and simulations no longer count')
    await form.getByRole('button', { name: 'Check if parts overlap' }).click()
    await expect(form).toContainText('No parts overlap.')
    await expect.poll(() => measured(page)).toMatch(/140/)
    await expect.poll(async () => (await canvas.screenshot()).equals(before)).toBe(false)
    await page.screenshot({ path: 'test-results/dimensions-changed.png' })

    await length.fill('-5')
    await length.press('Enter')
    await expect(form.getByRole('alert')).toHaveText('Length must be more than 0 mm')
    await form.getByLabel('Corner radius').fill('30')
    await length.fill('140')
    await length.press('Enter')
    await expect(form.getByRole('alert')).toContainText('stays as it was. Reason: corner radius must be below half')
    await page.screenshot({ path: 'test-results/dimensions-refused.png' })
    expect(await measured(page)).toMatch(/140/)
    await length.fill('wide')
    await length.press('Enter')
    await expect(form.getByRole('alert')).toHaveText('Length must be a number, such as 140.')
    await form.getByRole('button', { name: 'Cancel' }).click()
    await expect(length).toHaveValue('140')
    await page.reload()
    await openTab(page, '3D model')
    await page.getByRole('list', { name: 'Parts' }).getByRole('button', { name: 'Side plate (left)' }).click()
    await expect(length).toHaveValue('140')
  })
})

test('parts that can’t be changed say why', async ({ page }) => {
  await open(page, 'plates', 'Cube')
  const why = page.getByTestId('dimensions-why')
  await expect(why).toContainText('has no named dimensions')
  await page.getByRole('list', { name: 'Parts' }).getByRole('button', { name: 'Servo' }).click()
  await expect(why).toContainText('This is a bought part')
})

test('after the final approval, the way to a change is to reopen it', async ({ page }) => {
  await open(page, 'finished', 'Side plate (left)')
  const why = page.getByTestId('dimensions-why')
  await expect(why).toContainText('Final design is approved, so the parts are locked')
  await page.screenshot({ path: 'test-results/dimensions-locked.png' })
  await why.getByRole('button', { name: 'Reopen final design…' }).click()
  await page.getByRole('dialog').getByRole('button', { name: 'Reopen final design' }).click()
  await expect(page.getByRole('form', { name: 'Dimensions of Side plate' }).getByLabel('Length')).toHaveValue('80')
})

test('the agent offers versions, and the user looks at them and picks one', async ({ page }) => {
  await open(page, 'versions', 'Side plate (left)')
  await page.getByRole('button', { name: 'Dimensions' }).click()
  const agent = await Agent.start(server)
  const mm = (value: number) => ({ value, unit: 'mm' })
  const offer = () => agent.call('cad_offer_variants', {
    project_id: 'versions', part_id: 'plate', question: 'How stiff should the side plates be?', recommended_id: 'light',
    variants: [
      { id: 'light', title: 'Light', summary: 'Thin, with a hole in the middle.', pros: ['Prints fast'], cons: ['Bends when you lean on it'], parameters: { thickness: mm(3), centre_hole: mm(20) } },
      { id: 'stiff', title: 'Stiff', pros: ['Doesn’t bend'], cons: ['Much heavier'], parameters: { thickness: mm(12) }, material: 'petg' },
      { id: 'round', title: 'Round', script: 'from build123d import Cylinder\ndef build(radius=30):\n    return Cylinder(radius, 4)' },
    ],
  })
  try {
    const made = await offer()
    expect(made.ok).toBe(true)
    const card = page.getByTestId('variant-card')
    await expect(card).toContainText('How stiff should the side plates be?')
    await expect(card.getByRole('radio', { name: /Light/ })).toBeChecked()
    await card.getByRole('radio', { name: /Stiff/ }).check()
    await card.getByRole('button', { name: 'Show in 3D' }).click()
    await expect(page.getByTestId('preview-note')).toContainText('would look as “Stiff”')
    await expect.poll(() => measured(page)).toMatch(/12 mm/)
    await page.screenshot({ path: 'test-results/variants.png' })
    await card.getByRole('radio', { name: /Round/ }).check()
    await expect.poll(() => measured(page)).toMatch(/4 mm/)
    await page.screenshot({ path: 'test-results/variants-round.png' })
    await page.getByRole('button', { name: 'Show the real part' }).click()
    await expect.poll(() => measured(page)).toMatch(/\b5 mm/) // nothing has changed so far

    const refused = await agent.call('cad_pick_variant', { project_id: 'versions', part_id: 'plate', offer_id: made.data.offer.id, variant_id: 'stiff' })
    expect(refused).toMatchObject({ ok: false, data: { code: 'ValidationFailed' } })
    await card.getByRole('radio', { name: /Stiff/ }).check()
    await card.getByRole('button', { name: 'Use this version' }).click()
    await expect(card).toHaveCount(0)
    await expect.poll(() => measured(page)).toMatch(/12 mm/)
    expect((await agent.call('cad_get_variants', { project_id: 'versions', part_id: 'plate' })).data.offer).toMatchObject({ status: 'picked', picked_id: 'stiff' })
    const project = await (await fetch(`${BASE}/api/projects/versions`)).json()
    expect(Object.keys(project.approved_gates)).toEqual(['G1', 'G2', 'G3'])

    await offer()
    await card.getByRole('button', { name: 'None of these…' }).click()
    await card.getByRole('textbox').fill('Something with rounded corners')
    await card.getByRole('button', { name: 'Use none of these' }).click()
    await expect(card).toHaveCount(0)
    expect((await agent.call('cad_get_variants', { project_id: 'versions', part_id: 'plate' })).data.offer).toMatchObject({ status: 'declined', comment: 'Something with rounded corners' })
  } finally { agent.stop() }
})

test('the user points at a place, and the agent reads what is there', async ({ page }) => {
  await open(page, 'pointing', 'Cube')
  const canvas = page.locator('[data-testid=cad-scene] canvas')
  const box = (await canvas.boundingBox())!
  const card = page.getByTestId('spot-card')
  const marker = page.getByTestId('spot-marker')
  const middle = { x: box.width / 2, y: box.height / 2 }
  await canvas.click({ position: middle })
  await expect(card).toHaveCount(0) // only in this mode
  const button = page.getByRole('button', { name: 'Point and ask' })
  await button.click()
  await expect(page.getByText('Click the place on a part that you mean.')).toBeVisible()
  await canvas.click({ position: middle })
  await expect(card).toContainText(/of material behind it|wide and|corner/)
  await expect(marker).toBeVisible()
  const dot = (await marker.boundingBox())!
  expect(Math.hypot(dot.x + dot.width / 2 - box.x - middle.x, dot.y + dot.height / 2 - box.y - middle.y)).toBeLessThan(3)
  await expect(card.getByRole('button', { name: 'Send' })).toBeDisabled()
  await card.getByLabel('What should change here?').fill('Make this thicker')
  await page.screenshot({ path: 'test-results/point-and-ask.png' })
  const said = (await card.getByRole('status').textContent())!.replace(/\.$/, '').toLowerCase()
  await card.getByLabel('What should change here?').press('Enter')
  await expect(card).toHaveCount(0)
  await expect(marker).toHaveCount(0)
  const link = page.getByRole('log').getByRole('button', { name: /: (flat|hole|round|curved)/ })
  await expect(page.getByRole('log')).toContainText('Make this thicker')

  const agent = await Agent.start(server)
  try {
    const { messages } = (await agent.call('message_list', { project_id: 'pointing' })).data
    expect(messages).toHaveLength(1)
    expect(messages[0].text).toBe('Make this thicker')
    expect(messages[0].spot.description.toLowerCase()).toBe(said)
    expect(['left', 'right', 'cube', 'servo']).toContain(messages[0].spot.instance_id)
  } finally { agent.stop() }

  await openTab(page, 'Requirements')
  await link.click()
  await expect(marker).toBeVisible()
  await expect(card).toHaveCount(0) // it shows the place and doesn't ask again
  await page.screenshot({ path: 'test-results/point-shown.png' })
})

test('a part that is too large is split in the Print tab, changed, and put back together', async ({ page }) => {
  await open(page, 'splitting', 'Side plate (left)')
  await openTab(page, 'Print')
  const view = page.getByTestId('print-page')
  const ready = () => expect(view).toHaveAttribute('data-busy', 'false', { timeout: 60_000 })
  await page.getByRole('combobox', { name: 'Material', exact: true }).selectOption('pla', { timeout: 60_000 })
  await page.getByRole('button', { name: 'Add printer…' }).click()
  const form = page.getByRole('dialog')
  await form.getByLabel('Name').fill('Tiny')
  for (const [label, value] of [['Bed width', '58'], ['Bed depth', '58'], ['Tallest print', '62'], ['Nozzle', '0.4'], ['Layer height', '0.2']] as const) await form.getByLabel(label).fill(value)
  await form.getByRole('button', { name: 'Save' }).click()
  const whole = page.getByTestId('print-plate')
  await whole.getByRole('button', { name: 'Split it into pieces…' }).click({ timeout: 60_000 })
  const plan = page.getByRole('region', { name: 'Split Side plate' })
  await expect(plan).toContainText('2 pieces along X')
  await expect(plan.getByText('fits the printer')).toHaveCount(2)
  await page.screenshot({ path: 'test-results/split-plan.png' })
  await plan.getByRole('button', { name: 'Split it like this' }).click()
  const piece = page.getByTestId('print-plate-piece-2')
  await expect(piece).toContainText('× 2', { timeout: 30_000 })
  await expect(whole).toHaveCount(0)
  await ready()
  await expect(piece.locator('[data-check=bed]')).toHaveAttribute('data-status', 'ok')
  await page.screenshot({ path: 'test-results/split-done.png' })

  await openTab(page, '3D model')
  await page.getByRole('list', { name: 'Parts' }).getByRole('button', { name: /Side plate, piece 2 of 2 \(left/ }).click()
  const sizes = page.getByRole('form', { name: 'Dimensions of Side plate' })
  await expect(sizes).toContainText('All its pieces are made again')
  await sizes.getByLabel('Length').fill('90')
  await sizes.getByRole('button', { name: 'Change the part' }).click()
  await expect(sizes.getByRole('status')).toContainText('Changed', { timeout: 30_000 })
  await page.getByLabel('Spread apart').fill('0.6')
  await page.screenshot({ path: 'test-results/split-3d.png' })

  await openTab(page, 'Print')
  await expect(piece).toContainText('45 × 60', { timeout: 60_000 })
  await piece.getByRole('button', { name: 'Put Side plate back together' }).click()
  await expect(whole).toContainText('90 × 60', { timeout: 60_000 })
  await expect(piece).toHaveCount(0)
})

test('the user pushes on a part and sees where it would break', async ({ page }) => {
  await open(page, 'strength', 'Arm')
  await page.getByRole('button', { name: 'Test strength' }).click()
  const panel = page.getByRole('region', { name: 'Strength test' })
  await expect(panel).toContainText('Click the screw holes')
  const test_ = panel.getByRole('button', { name: 'Test it' })
  await expect(test_).toBeDisabled()
  await page.waitForTimeout(300) // the camera makes room for the panel
  const box = (await page.locator('[data-testid=cad-scene] canvas').boundingBox())!
  // Near the two ends of the arm, on its top.
  const end = (side: 1 | -1) => page.mouse.click(box.x + box.width / 2 + side * 0.2 * box.width, box.y + box.height / 2 + side * 0.067 * box.width)
  await end(-1)
  await panel.getByRole('checkbox', { name: 'Held 1 only near the point' }).check()
  await panel.getByRole('button', { name: 'Add: 2. What pushes on it?' }).click()
  await end(1)
  await panel.getByRole('checkbox', { name: 'Push 1 only near the point' }).check()
  await panel.getByRole('textbox', { name: 'Push 1' }).fill('0,5')
  await panel.getByLabel('Unit of push 1').selectOption('kg')
  await expect(page.getByTestId('scene-label').filter({ hasText: '0,5 kg' })).toBeVisible()
  await page.screenshot({ path: 'test-results/strength-setup.png' })
  await test_.click()
  const result = panel.getByTestId('strength-result')
  await expect(result).toContainText(/Holds about [\d.]+ times this load/, { timeout: 45_000 })
  const before = Number(await result.getAttribute('data-holds'))
  await expect(page.getByTestId('scene-label').filter({ hasText: 'Weakest place' })).toBeVisible()
  await page.waitForTimeout(300)
  await page.screenshot({ path: 'test-results/strength-result.png' })

  // Ten times the load, from the same setup.
  await panel.getByRole('button', { name: 'Change the test' }).click()
  await panel.getByRole('textbox', { name: 'Push 1' }).fill('5')
  await test_.click()
  await expect.poll(async () => Number(await result.getAttribute('data-holds').catch(() => 0)), { timeout: 45_000 }).toBeCloseTo(before / 10, 1)
  await page.screenshot({ path: 'test-results/strength-weak.png' })

  // The first load again, but it falls: that is much harder on the part.
  await panel.getByRole('button', { name: 'Change the test' }).click()
  await panel.getByRole('textbox', { name: 'Push 1' }).fill('0,5')
  await panel.getByRole('checkbox', { name: 'It falls onto the part' }).check()
  await panel.getByLabel('Height of the fall in cm').fill('5')
  await page.screenshot({ path: 'test-results/strength-fall-setup.png' })
  await test_.click()
  await expect(result).toContainText('times its weight', { timeout: 45_000 })
  expect(Number(await result.getAttribute('data-holds'))).toBeLessThan(before / 2)
  await page.screenshot({ path: 'test-results/strength-fall.png' })
  await panel.getByRole('button', { name: 'Close the strength test' }).click()
  await expect(panel).toHaveCount(0)

  // It stays in the activity list, and a click shows it again.
  await openTab(page, 'Requirements')
  await page.getByRole('log').getByRole('button', { name: /Strength of Arm/ }).first().click()
  await expect(result).toHaveAttribute('data-holds', String(before))
})
