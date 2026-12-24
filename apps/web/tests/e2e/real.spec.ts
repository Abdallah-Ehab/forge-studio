// The views on real backend output (see seed.py), since mocks can only be as right as our reading of the data format.
import { execFile } from 'node:child_process'
import { readFile } from 'node:fs/promises'
import { join } from 'node:path'
import { promisify } from 'node:util'
import { expect, openCircuit, openTab, painted, test } from './helpers'
import { BASE, BIN, ForgeServer, START_MS } from './server'

let server: ForgeServer
test.beforeAll(async () => {
  test.setTimeout(START_MS + 150_000)
  server = await ForgeServer.create()
  await promisify(execFile)(join(BIN, 'python'), [join(import.meta.dirname, 'seed.py')], { env: server.env })
  await server.start()
})
test.afterAll(async () => { await server?.remove() })

test('a circuit simulated by ngspice', async ({ page }) => {
  await page.goto(`${BASE}/?project=real-output`)
  await openCircuit(page)
  await expect(page.locator('[data-ref]')).toHaveCount(5)
  await expect(page.locator('[data-ref=U1]')).toContainText('esp32-devkitc-32e')
  await openCircuit(page, 'Recordings')
  await expect(page.getByTestId('time')).toContainText('of 60.0 ms')
  await expect(page.getByTestId('scope-A')).toContainText('M1')
  await expect(page.getByTestId('badge-M1')).toBeVisible()
  await expect(page.getByText(/no current data/)).toHaveCount(0) // every wire has its current channels
})

test('the live circuit reacts to its switch and sliders', async ({ page }) => {
  await page.goto(`${BASE}/?project=button-light`)
  await openCircuit(page)
  const bench = page.getByTestId('bench')
  const problems = page.getByRole('region', { name: 'Problems' })
  const button = page.locator('[data-ref=SW1]')
  await expect(problems).toContainText('No limits exceeded')
  await expect(button).toHaveAttribute('aria-pressed', 'false')
  await button.click()
  await expect(button).toHaveAttribute('aria-pressed', 'true')
  await expect(page.getByRole('switch', { name: /^SW1/ })).toHaveText('Pressed')
  await expect(bench).toHaveAttribute('data-busy', 'false')

  const current = page.getByTestId('scope-A')
  await expect(current).toContainText(/SW1\s*1\d\.\d mA/)
  await page.screenshot({ path: 'test-results/bench-on.png' })
  await button.click() // opening it cuts the current
  await expect(button).toHaveAttribute('aria-pressed', 'false')
  await expect(current).not.toContainText(/\d mA/)
  await page.screenshot({ path: 'test-results/bench-off.png' })
  await button.click()
  await expect(current).toContainText(/SW1\s*1\d\.\d mA/)

  const volts = page.getByRole('slider', { name: /^PS1/ })
  await volts.fill('12')
  await expect(problems).toContainText(/D1 current: .* where the limit is/)
  await expect(page.locator('[data-ref=D1] .fault')).toHaveCount(1) // the part itself is marked too
  await expect(page.getByRole('radio', { name: '20 ms' })).toBeChecked()

  await page.reload() // the copy is saved
  await openCircuit(page)
  await expect(button).toHaveAttribute('aria-pressed', 'true')
  await expect(page.getByRole('region', { name: 'Draft' })).toContainText('1 difference') // the voltage, not the button
  await page.getByRole('button', { name: 'Throw away' }).click()
  await page.getByRole('button', { name: 'Throw away my changes?' }).click()
  await expect(button).toHaveAttribute('aria-pressed', 'false')
  await expect(problems).toContainText('No limits exceeded')

  // The held button is only pressed while it is held.
  const hold = page.getByRole('button', { name: /^Hold SW1/ })
  await hold.focus()
  await page.keyboard.down('Space')
  await expect(button).toHaveAttribute('aria-pressed', 'true')
  await page.keyboard.up('Space')
  await expect(button).toHaveAttribute('aria-pressed', 'false')
  await expect(current).not.toContainText(/\d mA/)
  await page.reload() // letting go is saved too, and the next test starts from here
  await openCircuit(page)
  await expect(bench).toHaveAttribute('data-busy', 'false')
  await expect(button).toHaveAttribute('aria-pressed', 'false')
})

test('changes that still wait are saved when the user leaves', async ({ page }) => {
  await page.goto(`${BASE}/?project=button-light`)
  await openCircuit(page)
  const button = page.locator('[data-ref=SW1]')
  const bench = page.getByTestId('bench')
  await expect(bench).toHaveAttribute('data-busy', 'false')
  // Every simulation takes long, so that the second change has to wait.
  await page.route('**/tools/bench_simulate', async (route) => { await new Promise((done) => setTimeout(done, 1500)); await route.continue().catch(() => undefined) })
  await button.click()
  await page.getByRole('slider', { name: /^PS1/ }).fill('9')
  await openTab(page, 'Requirements') // before the first one has finished
  await openCircuit(page)
  await expect(button).toHaveAttribute('aria-pressed', 'true')
  await expect(page.getByRole('slider', { name: /^PS1/ })).toHaveValue('9')
  await page.unroute('**/tools/bench_simulate')
  await page.getByRole('button', { name: 'Throw away' }).click()
  await page.getByRole('button', { name: 'Throw away my changes?' }).click()
  await expect(button).toHaveAttribute('aria-pressed', 'false')
  await expect(bench).toHaveAttribute('data-busy', 'false')
})

test('the live circuit drives a motor from controller pins', async ({ page }) => {
  await page.goto(`${BASE}/?project=motor-bench`)
  await openCircuit(page)
  await page.getByRole('radio', { name: 'PWM' }).or(page.getByRole('button', { name: 'PWM' })).first().click()
  await expect(page.getByRole('slider', { name: /duty$/ })).toBeVisible()
  await expect(page.getByTestId('bench')).toHaveAttribute('data-busy', 'false')
  await expect(page.getByRole('region', { name: 'Problems' })).not.toContainText('wasn’t')
  await expect(page.getByTestId('scope-A')).toContainText(/M1\s*-?[\d.]+ m?A/) // the clock runs
  // Long names wrap instead of being cut off.
  const amps = page.getByTestId('scope-A')
  await amps.getByRole('button', { name: 'Current graph settings' }).click()
  await page.getByRole('dialog').getByRole('checkbox', { name: 'U2 AOUT1' }).check()
  await page.keyboard.press('Escape')
  const name = amps.getByTitle('I(U2.AOUT1)')
  await expect(name).toBeVisible()
  expect(await name.evaluate((el) => el.scrollWidth <= el.clientWidth + 1)).toBe(true)
  await page.screenshot({ path: 'test-results/bench-motor.png' })
})

test('a run is switched on, watched again and kept as a recording', async ({ page }) => {
  await page.goto(`${BASE}/?project=button-light`)
  await openCircuit(page, 'Recordings')
  await expect(page.getByText('No recordings yet')).toBeVisible()
  await openCircuit(page)
  const bench = page.getByTestId('bench')
  const button = page.locator('[data-ref=SW1]')
  await expect(bench).toHaveAttribute('data-busy', 'false')
  if ((await button.getAttribute('aria-pressed')) === 'false') await button.click()
  await expect(button).toHaveAttribute('aria-pressed', 'true')
  await expect(bench).toHaveAttribute('data-busy', 'false')
  const volts = page.getByTestId('scope-V')
  await page.getByRole('button', { name: 'Run', exact: true }).click()
  await expect(page.getByRole('button', { name: 'Pause' })).toBeVisible()
  await expect(bench).toHaveAttribute('data-busy', 'false')
  const repeat = page.getByTestId('transport').getByRole('button', { name: 'Repeat' })
  expect(await repeat.evaluate((el) => el.getBoundingClientRect().right <= el.closest('[data-testid=transport]')!.getBoundingClientRect().right)).toBe(true)
  const time = page.getByRole('slider', { name: 'Time' })
  await time.press('Home')
  await expect(volts).toContainText(/5V\s*0 V/) // the power is still off
  await page.screenshot({ path: 'test-results/run-start.png' })
  await time.press('End')
  await expect(volts).toContainText(/5V\s*(5|4\.99|5\.00) V/)
  await page.getByRole('button', { name: 'Play', exact: true }).click() // from the start again
  await expect(page.getByRole('button', { name: 'Pause' })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Play', exact: true })).toBeVisible({ timeout: 20_000 }) // it stands at the end

  await page.getByRole('button', { name: 'Save as recording' }).click()
  await page.getByRole('textbox', { name: 'Name of the recording' }).fill('Power on')
  await page.getByRole('button', { name: 'Save', exact: true }).click()
  await page.getByRole('button', { name: 'Show it' }).click()
  await expect(page.getByRole('combobox', { name: 'Run', exact: true })).toContainText('Power on (your draft)')
  await expect(page.getByTestId('time')).toContainText('of 20.0 ms')
  await page.screenshot({ path: 'test-results/run-saved.png' })
  await page.reload()
  await openCircuit(page, 'Recordings')
  await expect(page.getByTestId('time')).toContainText('of 20.0 ms') // kept
  await openCircuit(page)
  await expect(button).toHaveAttribute('aria-pressed', 'true')
  await button.click()
  await expect(button).toHaveAttribute('aria-pressed', 'false')
  await expect(bench).toHaveAttribute('data-busy', 'false')
})

test('live time keeps going, and shows a switch as it is pressed', async ({ page }) => {
  await page.goto(`${BASE}/?project=button-light`)
  await openCircuit(page)
  const button = page.locator('[data-ref=SW1]')
  const amps = page.getByTestId('scope-A')
  const now = async () => parseFloat((await page.getByTestId('live-time').textContent()) ?? '')
  await expect(page.getByTestId('bench')).toHaveAttribute('data-busy', 'false')
  await page.getByRole('button', { name: 'Live' }).click()
  await expect.poll(now).toBeGreaterThan(1)
  await expect(amps).not.toContainText(/\d mA/)
  await button.click()
  await expect(amps).toContainText(/SW1\s*1\d\.\d mA/, { timeout: 3000 })
  await expect(button).toHaveAttribute('aria-pressed', 'true')
  await page.waitForTimeout(1000)
  await button.click()
  await expect(amps).not.toContainText(/\d mA/, { timeout: 3000 })
  const before = await now()
  await expect.poll(now).toBeGreaterThan(before + 1)
  await page.screenshot({ path: 'test-results/live.png' })
  await page.getByRole('button', { name: 'Stop live' }).click()
  await expect(page.getByTestId('transport')).toBeVisible() // everything can be watched again
  await page.getByRole('button', { name: 'Save as recording' }).click()
  await page.getByRole('button', { name: 'Save', exact: true }).click()
  await page.getByRole('button', { name: 'Show it' }).click()
  await expect(page.getByTestId('time')).toContainText(/of [2-9]\.\d+ s/)
})

test('live PWM goes in slow motion', async ({ page }) => {
  await page.goto(`${BASE}/?project=motor-bench`)
  await openCircuit(page)
  await expect(page.getByTestId('bench')).toHaveAttribute('data-busy', 'false')
  const low = page.getByRole('radio', { name: 'Low' }).first()
  await low.click()
  await expect(low).toBeChecked()
  await expect(page.getByTestId('bench')).toHaveAttribute('data-busy', 'false')
  await page.getByRole('button', { name: 'Live' }).click()
  await expect(page.getByTestId('live')).toContainText('Press a switch')
  await page.getByRole('radio', { name: 'PWM' }).or(page.getByRole('button', { name: 'PWM' })).first().click()
  await expect(page.getByTestId('live')).toContainText('1 s here is 20 ms')
  await expect(page.getByTestId('scope-A')).toContainText(/M1\s*-?[\d.]+ m?A/)
  await expect.poll(async () => parseFloat((await page.getByTestId('live-time').textContent()) ?? ''), { timeout: 30_000 }).toBeGreaterThan(60)
  await page.screenshot({ path: 'test-results/live-pwm.png' })
  await page.getByRole('radio', { name: 'Low' }).first().click()
  await expect(page.getByTestId('live')).toContainText('Press a switch', { timeout: 30_000 }) // back to normal speed
})

test('a circuit that is new to the user draws itself once, and a click skips it', async ({ page }) => {
  const building = page.locator('[data-building=true]')
  const pin = page.locator('[data-pin="R1.1"]')
  await page.goto(`${BASE}/?project=button-light`)
  await openTab(page, 'Circuit')
  await expect(building).toHaveCount(1)
  await page.waitForTimeout(500)
  await page.screenshot({ path: 'test-results/build.png' })
  await expect(building).toHaveCount(0, { timeout: 5000 })
  await expect(pin).toBeVisible()
  await page.reload()
  await openTab(page, 'Circuit')
  await expect(pin).toBeVisible()
  await expect(building).toHaveCount(0)

  await page.evaluate(() => localStorage.removeItem('forge.seen'))
  await page.reload()
  await openTab(page, 'Circuit')
  await expect(building).toHaveCount(1)
  await page.locator('[data-ref=R1]').click({ force: true })
  await expect(building).toHaveCount(0, { timeout: 500 })
  await expect(page.getByRole('region', { name: 'Selected part R1' })).toBeVisible() // the click still counts
})

test.describe('trouble', () => {
  test.use({ allowErrors: [/Failed to load resource|reading 'length'|error occurred in/] })
  test('an older server is noticed before anything is opened', async ({ page }) => {
    let old = true
    const tools: string[] = []
    page.on('request', (r) => { if (r.url().includes('/tools/')) tools.push(r.url()) })
    await page.route('**/api/web', (r) => (old ? r.fulfill({ status: 404, json: { detail: 'Not Found' } }) : r.continue()))
    await page.goto(`${BASE}/?project=draft-bench`)
    await expect(page.getByRole('alert')).toContainText('Restart Forge to continue')
    await page.screenshot({ path: 'test-results/outdated.png' })
    expect(tools).toEqual([])
    old = false
    await expect(page.getByRole('tab', { name: 'Circuit', exact: true })).toBeVisible() // by itself
  })

  test('a crash in one tab leaves a way out', async ({ page }) => {
    await page.route('**/tools/bench_open', async (r) => {
      const res = await r.fetch()
      const { changes: _, ...rest } = (await res.json()) as { changes: string[] }
      await r.fulfill({ response: res, json: rest })
    })
    await page.goto(`${BASE}/?project=draft-bench`)
    await openTab(page, 'Circuit')
    await expect(page.getByRole('alert')).toContainText('Something went wrong')
    await openTab(page, 'Requirements')
    await expect(page.getByRole('alert')).toHaveCount(0)
    await expect(page.getByRole('tab', { name: 'Requirements' })).toHaveAttribute('aria-selected', 'true')
  })
})

test('a draft becomes the design', async ({ page }) => {
  await page.goto(`${BASE}/?project=draft-bench`)
  await openCircuit(page)
  const draft = page.getByRole('region', { name: 'Draft' })
  await expect(page.locator('[data-ref]')).toHaveCount(4)
  await expect(draft).toHaveCount(0)
  await page.locator('[data-ref=R1]').click()
  await page.getByRole('button', { name: 'Delete' }).click()
  await expect(draft).toContainText('aren’t in the design yet')
  await draft.getByText(/^\d+ differences?$/).click()
  await expect(draft).toContainText('Removed R1')
  await page.screenshot({ path: 'test-results/draft.png' })
  await draft.getByRole('button', { name: 'Show the design' }).click()
  await expect(page.locator('[data-ref]')).toHaveCount(4)
  await draft.getByRole('button', { name: 'Back to my draft' }).click()
  await expect(page.locator('[data-ref]')).toHaveCount(3)
  await draft.getByRole('button', { name: 'Use as the design' }).click()
  await expect(page.getByText('Your draft is now the design')).toBeVisible()
  await expect(draft).toHaveCount(0)
  await page.reload()
  await openCircuit(page)
  await expect(page.locator('[data-ref]')).toHaveCount(3)
  await expect(draft).toHaveCount(0)
})

test('a draft waits until the concept is approved', async ({ page }) => {
  await page.goto(`${BASE}/?project=motor-bench`)
  await openCircuit(page)
  await page.locator('[data-ref=M1]').click()
  await page.getByRole('button', { name: 'Turn' }).click()
  const draft = page.getByRole('region', { name: 'Draft' })
  await expect(draft).toContainText('once the concept is approved')
  await expect(draft.getByRole('button', { name: 'Use as the design' })).toBeDisabled()
  await page.getByRole('button', { name: 'Undo' }).click()
  await expect(draft).toHaveCount(0)
})

test('a project that is only a circuit has two approvals and no 3D tabs', async ({ page }) => {
  await page.goto(`${BASE}/?project=only-a-circuit`)
  const steps = page.getByRole('list', { name: 'Progress' })
  const card = page.getByTestId('gate-card')
  await expect(steps.getByRole('listitem')).toHaveCount(5)
  await expect(card).toContainText('no mechanism, 3D parts or motion simulation')
  await card.getByText('1 requirement that Forge won’t check').click()
  await expect(card).toContainText('It costs little')
  await page.screenshot({ path: 'test-results/circuit-only-card.png' })
  await page.getByRole('tab', { name: '3D model' }).click()
  await card.getByRole('button', { name: 'Approve concept' }).click()
  await expect(steps.getByRole('listitem')).toHaveText(['Concept', 'Circuit', 'Build files'])
  await expect(page.getByRole('tab', { name: '3D model' })).toHaveCount(0)
  await expect(page.getByRole('tab', { selected: true })).toHaveCount(1)
  await page.screenshot({ path: 'test-results/circuit-only.png' })
  await page.reload()
  await expect(steps.getByRole('listitem')).toHaveCount(3)
})

test('a circuit is built, cut and mended with the mouse', async ({ page }) => {
  await page.goto(`${BASE}/?project=blank-bench`)
  await openCircuit(page)
  const bench = page.getByTestId('bench')
  const problems = page.getByRole('region', { name: 'Problems' })
  const settled = () => expect(bench).toHaveAttribute('data-busy', 'false')
  await expect(problems).toContainText('Nothing is connected yet')
  await page.getByRole('tab', { name: 'Add parts' }).click()
  await page.getByRole('button', { name: 'Bench supply or test source' }).click()
  await expect(page.locator('[data-ref=PS1]')).toBeVisible()
  await page.getByRole('searchbox', { name: 'Find a part' }).fill('red led')
  await page.getByRole('button', { name: '5 mm red LED' }).click()
  await expect(page.locator('[data-ref=D1]')).toBeVisible()
  await page.getByRole('searchbox', { name: 'Find a part' }).fill('resistor')
  const surface = (await page.getByRole('group', { name: 'Schematic' }).boundingBox())!
  await page.getByRole('button', { name: 'Resistor', exact: true }).dragTo(page.getByRole('group', { name: 'Schematic' }), { targetPosition: { x: surface.width / 2, y: surface.height * 0.2 } })
  await expect(page.locator('[data-ref=R1]')).toBeVisible()
  await settled()

  const middle = async (sel: string) => { const b = (await page.locator(sel).boundingBox())!; return { x: b.x + b.width / 2, y: b.y + b.height / 2 } }
  const drag = async (from: { x: number; y: number }, to: { x: number; y: number }) => {
    await page.mouse.move(from.x, from.y)
    await page.mouse.down()
    await page.mouse.move((from.x + to.x) / 2, (from.y + to.y) / 2, { steps: 3 })
    await page.mouse.move(to.x, to.y, { steps: 3 })
    await page.mouse.up()
    await settled()
  }
  const wire = async (a: string, b: string) => drag(await middle(`[data-pin="${a}"]`), await middle(`[data-pin="${b}"]`))
  await wire('PS1.V+', 'R1.1')
  await wire('R1.2', 'D1.A')
  await expect(problems).toContainText('Not finished')
  await page.getByRole('searchbox', { name: 'Find a part' }).fill('gnd')
  const ground = page.getByRole('button', { name: /^Ground/ })
  await ground.click()
  await expect(bench).toContainText('Click the pin or wire to connect to ground')
  const minus = await middle('[data-pin="PS1.V-"]')
  await page.mouse.click(minus.x, minus.y)
  await expect(page.locator('[data-net=GND]')).toHaveCount(1)
  const [cathode, drawing] = [await middle('[data-pin="D1.K"]'), (await page.getByRole('group', { name: 'Schematic' }).boundingBox())!]
  await ground.dragTo(page.getByRole('group', { name: 'Schematic' }), { targetPosition: { x: cathode.x - drawing.x, y: cathode.y - drawing.y }, force: true })
  await settled()
  await expect(problems).not.toContainText('Not finished')
  await expect(problems).toContainText('No limits exceeded')
  // Nothing the user built draws itself again, now or later.
  await expect(page.locator('[data-building=false]')).toHaveCount(1)
  await page.reload()
  await openCircuit(page)
  await expect(page.locator('[data-ref=R1]')).toBeVisible()
  await expect(page.locator('[data-building=false]')).toHaveCount(1)
  await page.getByRole('tab', { name: 'Add parts' }).click()
  const current = page.getByTestId('scope-A')
  await expect(current).toContainText(/\d µA/) // through 10 kohm

  await page.locator('[data-ref=R1]').click()
  const selected = page.getByRole('region', { name: 'Selected part R1' })
  await selected.getByRole('textbox', { name: 'Value' }).fill('330')
  await selected.getByRole('textbox', { name: 'Value' }).press('Enter')
  await expect(current).toContainText(/\d mA/)
  await expect.poll(() => painted(page, 'canvas.pointer-events-none')).toBeGreaterThan(0.002) // wires and light

  const at = await middle('[data-ref=R1]')
  await drag(at, { x: at.x + 60, y: at.y - 40 })
  const moved = await middle('[data-ref=R1]')
  expect(Math.abs(moved.x - at.x - 60)).toBeLessThan(12)
  await page.screenshot({ path: 'test-results/bench-built.png' })

  await page.locator('[data-net=N2] path[stroke=transparent]').nth(1).click({ force: true })
  await page.getByRole('button', { name: 'Cut wire' }).click()
  await expect(problems).toContainText('Not finished')
  await expect(current).not.toContainText(/\d mA/)
  await page.screenshot({ path: 'test-results/bench-cut.png' })
  await bench.focus()
  await page.keyboard.press('Control+z')
  await expect(page.locator('[data-net=N2]')).toHaveCount(1)
  await expect(current).toContainText(/\d mA/)

  // The same without dragging.
  await page.locator('[data-ref=R1]').click()
  await selected.getByRole('button', { name: 'Disconnect R1.2' }).click()
  await expect(problems).toContainText('Not finished')
  await selected.getByRole('combobox', { name: 'Connect R1.2 to' }).selectOption('D1.A')
  await expect(problems).not.toContainText('Not finished')
  await page.getByRole('button', { name: 'Delete' }).click()
  await expect(page.locator('[data-ref=R1]')).toHaveCount(0)
  await page.getByRole('button', { name: 'Throw away' }).click()
  await page.getByRole('button', { name: 'Throw away my changes?' }).click()
  await expect(page.locator('[data-ref]')).toHaveCount(0)
})

test('files download without any agent', async ({ page }) => {
  await page.goto(`${BASE}/?project=real-output`)
  await page.getByRole('button', { name: 'Download files' }).click()
  const dialog = page.getByRole('dialog')
  const saved = page.waitForEvent('download')
  await dialog.getByRole('button', { name: 'Download', exact: true }).click()
  const file = await saved
  expect(file.suggestedFilename()).toBe('real-output-files.zip')
  expect((await readFile(await file.path())).subarray(0, 2).toString()).toBe('PK')
  await expect(dialog.getByRole('status')).toContainText('The download has started.')
})

test('CAD parts, and an overlap that only happens when a joint moves', async ({ page }) => {
  await page.goto(`${BASE}/?project=real-output`)
  await openTab(page, '3D model')
  await expect.poll(() => painted(page, '[data-testid=cad-scene] canvas')).toBeGreaterThan(0.1)
  const overlaps = page.getByTestId('overlaps')
  await expect(overlaps).toContainText('with tilt at 45°')
  const label = page.getByTestId('scene-label')
  await expect(label).toHaveCount(0) // at home the parts are clear of each other
  await overlaps.getByRole('button', { name: 'Show this position' }).first().click()
  await expect(label).toHaveText(/^Overlap .* mm³$/)
})

test('a large circuit without position hints is laid out', async ({ page }) => {
  await page.goto(`${BASE}/?project=large-circuit`)
  await openCircuit(page)
  await expect(page.locator('[data-ref=U2]')).toBeVisible()
  await expect(page.locator('[data-net="12V"] path').first()).toBeAttached()
})

test('MuJoCo runs: the small motor stalls, and gears fix it', async ({ page }) => {
  await page.goto(`${BASE}/?project=real-motion`)
  await openTab(page, 'Motion sim')
  await page.getByRole('button', { name: 'Compare runs' }).click()
  await page.getByRole('button', { name: 'Pause' }).click()
  await page.getByTestId('marker').first().click()
  const panes = page.getByTestId('motion-pane')
  const [stalled, geared] = [panes.filter({ hasText: 'Failed' }), panes.filter({ hasText: 'Passed' })]
  await expect(stalled.getByTestId('gauge-tilt_motor')).toHaveAttribute('data-over', 'true')
  await expect(stalled.getByTestId('stall-note')).toContainText('stalls at 45 deg')
  await expect(geared.getByTestId('gauge-tilt_motor')).toHaveAttribute('data-over', 'false')
  await expect.poll(() => painted(page, '[aria-label^="Motion replay"] canvas')).toBeGreaterThan(0.05)
})

test('a trade-off with scores from the catalog and a calculated load', async ({ page }) => {
  await page.goto(`${BASE}/?project=real-motion`)
  await openTab(page, 'Mechanism')
  await expect(page.getByTestId('tradeoff-card')).toHaveCount(3)
  await expect(page.getByTestId('tradeoff-card').filter({ hasText: 'Recommended' })).toHaveCount(1)
  await expect(page.getByTestId('derivation')).toContainText('=')
  await expect(page.getByTestId('radar').locator('svg polygon[fill-opacity]')).toHaveCount(3)
  await expect(page.getByTestId('radar').getByRole('rowheader')).toHaveCount(9)
  await expect(page.getByTestId('radar').getByRole('rowheader').last()).toBeInViewport({ ratio: 1 })
})

test('a project that is only 3D parts has no circuit, and its measurements are the evidence', async ({ page }) => {
  await page.goto(`${BASE}/?project=only-parts-concept`)
  const steps = page.getByRole('list', { name: 'Progress' })
  const card = page.getByTestId('gate-card')
  await expect(card).toContainText('no circuit, motors or motion simulation')
  await card.getByText('1 requirement that Forge won’t check').click()
  await expect(card).toContainText('It survives a fall')
  await expect(card.getByText('At most 60 mm high')).toHaveCount(0)
  await card.getByRole('button', { name: 'Approve concept' }).click()
  await expect(steps.getByRole('listitem')).toHaveText(['Concept', 'Final design', 'Build files'])
  for (const name of ['Circuit', 'Code', 'Motion sim']) await expect(page.getByRole('tab', { name, exact: true })).toHaveCount(0)

  await page.goto(`${BASE}/?project=only-parts-final`)
  await card.getByRole('button', { name: /Height of the stand/ }).click()
  await expect(page.getByRole('tab', { selected: true })).toHaveText('3D model')
  await expect(page.getByTestId('run-details')).toContainText('size of the whole assembly along z')
  await expect(page.getByTestId('run-details')).toContainText('55')
  await page.waitForTimeout(2500)
  await page.screenshot({ path: 'test-results/only-parts.png' })
  await card.getByRole('button', { name: 'Approve final design' }).click()
  await expect(card).toHaveCount(0)
  await expect(steps.locator('[aria-current]')).toContainText('Build files')
})

test('a circuit in a case shows the box and what was checked', async ({ page }) => {
  await page.goto(`${BASE}/?project=lamp-in-a-case`)
  await page.getByRole('button', { name: /Everything fits in the case/ }).first().click()
  const details = page.getByTestId('run-details')
  await expect(details).toContainText('SW1 can be reached from the front')
  await expect(details).toContainText('Dimensions of board: measured by the user')
  await expect(details).not.toContainText('expected')
  await page.getByRole('tab', { name: '3D model' }).click()
  await page.waitForTimeout(3500)
  await page.screenshot({ path: 'test-results/case.png' })
  await page.getByRole('slider').first().fill('0.6')
  await page.waitForTimeout(800)
  await page.screenshot({ path: 'test-results/case-open.png' })
})
