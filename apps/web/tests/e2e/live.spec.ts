// Against a real `forge serve` (which serves the built UI) and a real agent process over MCP stdio.
import { execFile } from 'node:child_process'
import { readFile } from 'node:fs/promises'
import { join } from 'node:path'
import { promisify } from 'node:util'
import { dotVelocity, FlowModel } from '../../src/lib/flow'
import { RunFrames } from '../../src/lib/frames'
import { layoutCircuit, pinTerm } from '../../src/lib/graph'
import { applyEvents, initialState } from '../../src/state/reducer'
import type { ForgeEvent } from '../../src/types/forge'
import { Agent } from './agent'
import { expect, lastSeq, openCircuit, openTab, test } from './helpers'
import { BASE, BIN, ForgeServer, START_MS } from './server'

let server: ForgeServer
let agent: Agent

test.beforeAll(async () => {
  test.setTimeout(START_MS + 60_000)
  server = await ForgeServer.create()
  await server.start()
  agent = await Agent.start(server)
})
test.afterAll(async () => {
  agent?.stop()
  await server?.remove()
})

const requirement = { id: 'R1', text: 'Carries a 300 g camera', category: 'performance', target: { value: 300, unit: 'g' }, comparator: 'ge' }
const newProject = async (name: string): Promise<string> => (await agent.call('project_create', { name })).data.project.id as string

test('a project made by another process appears, and its tool calls show up live', async ({ page }) => {
  await page.goto(BASE)
  await expect(page.getByText('None yet. Describe one to start.')).toBeVisible()
  const id = await newProject('Camera slider')
  await page.getByRole('button', { name: /Camera slider/ }).click() // the list updates by itself
  await expect(page.getByTestId('connection')).toHaveText('Live')
  await expect(page.getByTestId('tool-call').filter({ hasText: 'Create project' })).toHaveCount(1)

  expect((await agent.call('requirements_set', { project_id: id, requirements: [requirement] })).ok).toBe(true)
  await expect(page.getByTestId('tool-call').filter({ hasText: 'Set requirements' })).toHaveCount(1)
  await expect(page.getByRole('cell', { name: 'Carries a 300 g camera' })).toBeVisible()
})

const concepts = (title: string) => ({
  title, summary: 'Two layouts.', recommended_option_id: 'a',
  options: [{ id: 'a', title: 'Belt slider' }, { id: 'b', title: 'Screw slider' }],
})
async function propose(id: string, title: string): Promise<string> {
  const { data } = await agent.call('proposal_create', { project_id: id, ...concepts(title) })
  const proposal = data.proposal.id as string
  expect((await agent.call('workflow_request_approval', { project_id: id, proposal_id: proposal })).ok).toBe(true)
  return proposal
}
const latest = async (id: string) => (await agent.call('decision_get_latest', { project_id: id })).data.decision
const project = async (id: string) => (await fetch(`${BASE}/api/projects/${id}`)).json()

test('what the agent does to the draft draws itself while it is open', async ({ page }) => {
  const id = await newProject('Shared draft')
  const edit = async (...operations: object[]) => expect((await agent.call('bench_edit', { project_id: id, operations })).ok).toBe(true)
  await agent.call('bench_open', { project_id: id })
  await edit({ op: 'add', part_id: 'generic-dc-source', x: 0, y: 0 })
  await page.goto(`${BASE}/?project=${id}`)
  await openCircuit(page)
  await expect(page.locator('[data-ref=PS1]')).toBeVisible()
  await expect(page.locator('[data-building=false]')).toHaveCount(1, { timeout: 5000 })
  await edit({ op: 'add', part_id: 'resistor-generic', x: 10, y: 0, value: { value: 220, unit: 'ohm' } }, { op: 'connect', a: 'PS1.V+', b: 'R1.1' })
  await expect(page.locator('[data-ref=R1] .part-build, [data-ref=R1].part-build')).toHaveCount(1)
  await expect(page.locator('[data-ref=PS1] .part-build, [data-ref=PS1].part-build')).toHaveCount(0) // it was there already
  await expect(page.locator('[data-building=false]')).toHaveCount(1, { timeout: 5000 })
  await expect(page.locator('[data-ref]')).toHaveCount(2)
})

test('what if a value were different, or a bit off', async ({ page }) => {
  const id = await newProject('What if')
  await agent.call('bench_open', { project_id: id })
  const made = await agent.call('bench_edit', { project_id: id, operations: [
    { op: 'add', part_id: 'generic-dc-source', x: 0, y: 0 }, { op: 'add', part_id: 'resistor-generic', x: 12, y: -6, value: { value: 330, unit: 'ohm' } },
    { op: 'add', part_id: 'kingbright-wp7113id', x: 24, y: 0 }, { op: 'connect', a: 'PS1.V+', b: 'R1.1' }, { op: 'connect', a: 'R1.2', b: 'D1.A' },
    { op: 'ground', pin: 'PS1.V-' }, { op: 'ground', pin: 'D1.K' }] })
  expect(made.ok).toBe(true)
  await page.setViewportSize({ width: 1366, height: 768 })
  await page.goto(`${BASE}/?project=${id}`)
  await openCircuit(page)
  await page.getByRole('tab', { name: 'What if' }).click()

  const other = page.getByRole('region', { name: 'Try other values' })
  await expect(other.getByLabel('Change')).toHaveValue('R1')
  await other.getByLabel('Try from').fill('plenty')
  await other.getByRole('button', { name: 'Try' }).click()
  await expect(other.getByRole('alert')).toContainText('Write them like 220 and 4.7k')
  await other.getByLabel('Try from').fill('10')
  await other.getByLabel('Try to').fill('1k')
  await other.getByRole('button', { name: 'Try' }).click()
  await expect(other.getByTestId('sweep')).toContainText('Values with a red dot break a limit.')
  await expect(other.getByRole('img', { name: /^I\(D1\) from/ })).toBeVisible()
  const look = other.getByRole('slider', { name: 'Look at one value' })
  await look.fill('0')
  await expect(other.getByTestId('sweep')).toContainText('D1')
  await look.fill('8')
  await expect(other.getByTestId('sweep')).toContainText('No limits exceeded')
  await page.screenshot({ path: 'test-results/what-if.png' })
  const fits = await page.getByTestId('transport').evaluate((bar) => bar.scrollWidth <= bar.clientWidth && bar.parentElement!.scrollWidth <= bar.parentElement!.clientWidth)
  expect(fits, 'all buttons of the player are visible').toBe(true)
  await other.getByRole('button', { name: 'Use this value' }).click()
  await expect(other.getByLabel('Change').locator('option').first()).toHaveText('R1, 1 kΩ')
  await expect(other).not.toContainText('The circuit has changed') // only what was varied has

  const real = page.getByRole('region', { name: 'Try with real parts' })
  await real.getByRole('button', { name: 'Try the worst cases' }).click()
  await expect(real.getByTestId('spread')).toContainText('No limit exceeded in 7 runs')
  await expect(real.getByTestId('spread')).toContainText('matters most')
  await real.scrollIntoViewIfNeeded()
  await page.screenshot({ path: 'test-results/what-if-real.png' })
  await page.keyboard.press('Escape')
  await agent.call('bench_edit', { project_id: id, operations: [{ op: 'set_value', ref: 'R1', value: { value: 100, unit: 'ohm' } }] })
  await expect(real).toContainText('The circuit has changed since then')
})

test.describe('code', () => {
  test.use({ allowErrors: [/status of 409/] })
  test('code: a starter from the circuit, saved while typing, and shared with the agent', async ({ page }) => {
  const id = await newProject('Blinker')
  await agent.call('bench_open', { project_id: id })
  await page.goto(`${BASE}/?project=${id}`)
  await openTab(page, 'Code')
  await expect(page.getByText('No microcontroller yet')).toBeVisible()
  const operations = [
    { op: 'add', part_id: 'arduino-uno-r3', x: 0, y: 0 }, { op: 'add', part_id: 'resistor-generic', x: 20, y: 0, value: { value: 220, unit: 'ohm' } },
    { op: 'add', part_id: 'kingbright-wp7113id', x: 30, y: 0 }, { op: 'connect', a: 'U1.D9', b: 'R1.1' }, { op: 'connect', a: 'R1.2', b: 'D1.A' },
  ]
  expect((await agent.call('bench_edit', { project_id: id, operations })).ok).toBe(true)
  const editor = page.getByRole('textbox', { name: 'Code of U1' })
  const state = page.getByTestId('save-state')
  await expect(editor).toContainText('const int D1_PIN = 9;') // the open tab follows the draft
  await expect(state).toHaveText('Not saved yet')
  await expect(page.getByRole('button', { name: 'Insert pin 9' })).toContainText('R1 (220 ohm), then D1')

  await editor.press('Control+End')
  await editor.pressSequentially('// hello')
  await expect(state).toHaveText('Saved')
  const read = async () => (await agent.call('firmware_get', { project_id: id, ref: 'U1' })).data.boards[0] as { code: string; revision: string }
  expect((await read()).code).toMatch(/\/\/ hello$/)
  await editor.pressSequentially(' there') // leaving at once loses nothing
  await openTab(page, 'Circuit')
  await openTab(page, 'Code')
  await expect(editor).toContainText('// hello there')
  await expect.poll(async () => (await read()).code).toMatch(/there$/)

  const write = async (code: string) => expect((await agent.call('firmware_set', { project_id: id, ref: 'U1', code, revision: (await read()).revision })).ok).toBe(true)
  await write('void setup() {}\nvoid loop() { delay(500); } // agent\n')
  await expect(editor).toContainText('// agent')
  await expect(page.getByTestId('tool-call').filter({ hasText: 'Write code' })).toHaveCount(1)
  await page.screenshot({ path: 'test-results/code.png' })
  await editor.press('Control+z')
  await expect(editor).toContainText('// hello there') // undo brings back what the agent replaced
  await expect(state).toHaveText('Saved')

  await page.route('**/tools/firmware_set', async (r) => { await write('// newer\n'); await r.continue() }, { times: 1 })
  await editor.press('Control+End')
  await editor.pressSequentially('!')
  await expect(page.getByRole('alert')).toContainText('Which version do you want?')
  await page.screenshot({ path: 'test-results/code-conflict.png' })
  await page.getByRole('button', { name: 'Use the other one' }).click()
  await expect(editor).toHaveText(/^\s*\/\/ newer\s*$/)
  await expect(state).toHaveText('Saved')

  const saved = page.waitForEvent('download')
  await page.getByRole('button', { name: 'Download sketch' }).click()
  const file = await saved
  expect(file.suggestedFilename()).toBe('U1.ino')
  expect(await readFile(await file.path(), 'utf8')).toBe('// newer\n')

  await write('void setup() {\n  pinMode(9, OUTPUT)\n  digitalWrite(9, HIGH);\n}\nvoid loop() {}\n')
  await expect(editor).toContainText('pinMode(9')
  await page.getByRole('button', { name: 'Check code' }).click()
  const result = page.getByTestId('code-check').or(page.getByText('needs the free program arduino-cli'))
  await expect(result).toBeVisible({ timeout: 30_000 })
  if (await page.getByTestId('code-check').isVisible()) { // arduino-cli is optional
    await expect(result).toContainText('One mistake stops this code')
    await expect(result).toContainText("expected ';'")
    await page.screenshot({ path: 'test-results/code-mistake.png' })
    await page.getByRole('button', { name: 'Line 3' }).click()
    await page.keyboard.press('ArrowUp')
    await page.keyboard.press('End')
    await page.keyboard.type(';')
    await expect(result).toHaveCount(0) // an old answer isn't shown for new code
    await page.getByRole('button', { name: 'Check code' }).click()
    await expect(result).toContainText('No mistakes that stop it', { timeout: 30_000 })
    await page.screenshot({ path: 'test-results/code-good.png' })
    await agent.call('bench_edit', { project_id: id, operations: [{ op: 'connect', a: 'D1.K', b: 'U1.GND' }, { op: 'add', part_id: 'pushbutton-generic', x: 0, y: 30 }, { op: 'connect', a: 'SW1.1', b: 'U1.D2' }, { op: 'connect', a: 'SW1.2', b: 'U1.GND' }] })
    await write('void setup() {\n  pinMode(9, OUTPUT);\n  pinMode(2, INPUT_PULLUP);\n  Serial.begin(9600);\n}\nvoid loop() {\n  bool pressed = digitalRead(2) == LOW;\n  digitalWrite(9, pressed);\n  Serial.println(pressed ? "pressed" : "waiting");\n  delay(250);\n}\n')
    await expect(editor).toContainText('INPUT_PULLUP')
    await page.getByRole('button', { name: 'Run code' }).click()
    const runner = page.getByTestId('code-run')
    await runner.getByLabel('Run for').fill('2')
    await runner.getByLabel('Press SW1 at').fill('5')
    await expect(runner.getByRole('alert')).toContainText('between 0 and 2')
    await runner.getByLabel('Press SW1 at').fill('0.9')
    await runner.getByRole('button', { name: 'Start' }).click()
    await expect(runner).toContainText('It ran for 2 s.', { timeout: 60_000 })
    await expect(page.getByTestId('serial')).toHaveText(/waiting\s+pressed\s+waiting/)
    await page.screenshot({ path: 'test-results/code-run.png' })
    await runner.getByRole('button', { name: 'Watch it in the circuit' }).click()
    await expect(page.getByText('Code of U1').first()).toBeVisible()
    await page.waitForTimeout(2500)
    await page.screenshot({ path: 'test-results/code-watch.png' })
  }
})

  test('code: upload to a real board, step by step', async ({ page }) => {
    const id = await newProject('Upload')
    await agent.call('bench_open', { project_id: id })
    await agent.call('bench_edit', { project_id: id, operations: [
      { op: 'add', part_id: 'arduino-uno-r3', x: 0, y: 0 }, { op: 'add', part_id: 'resistor-generic', x: 20, y: 0, value: { value: 220, unit: 'ohm' } }, { op: 'connect', a: 'U1.D9', b: 'R1.1' },
    ] })
    // The tests have no Arduino on a cable, so its answers are made up here. Python tests upload to a pretend board.
    const none = { port: '/dev/ttyUSB0', name: null, board: null }
    let boards: object[] = []
    const sent: { ref: string; port: string; revision: string }[] = []
    await page.route('**/tools/firmware_ports', (r) => r.fulfill({ json: { boards } }))
    await page.route('**/tools/firmware_upload', async (r) => {
      sent.push(r.request().postDataJSON())
      await new Promise((done) => setTimeout(done, 400))
      await r.fulfill({ json: { port: '/dev/ttyACM0', message: 'The program is on the board at /dev/ttyACM0, and it runs now.' } })
    })
    // It prints a wave, faster than a real board would.
    let [printed, heard] = [0, '']
    await page.route('**/tools/firmware_monitor_open', (r) => r.fulfill({ json: { session_id: 'monitor-1', speed: 9600, speeds: [9600, 115200] } }))
    await page.route('**/tools/firmware_monitor_close', (r) => r.fulfill({ json: { stopped: true } }))
    await page.route('**/tools/firmware_monitor_read', async (r) => {
      heard += r.request().postDataJSON().send ?? ''
      await new Promise((done) => setTimeout(done, 40))
      const line = () => `light: ${Math.round(500 + 300 * Math.sin(printed++ / 9))}, limit: 400\n`
      await r.fulfill({ json: { text: Array.from({ length: 5 }, line).join(''), ended: printed > 150 && heard ? 'The board on /dev/ttyACM0 is gone.' : null } })
    })
    await page.goto(`${BASE}/?project=${id}`)
    await openTab(page, 'Code')
    await page.getByRole('button', { name: 'Upload', exact: true }).click()
    const panel = page.getByTestId('uploader')
    await expect(panel).toContainText('No board found')
    boards = [{ ...none, problem: 'Your user account may not use /dev/ttyUSB0 yet.' }, { port: '/dev/ttyACM0', name: 'Arduino Uno', board: 'arduino:avr:uno', problem: null }]
    await panel.getByRole('button', { name: 'Look again' }).click()
    await expect(panel.getByLabel('Board')).toHaveValue('/dev/ttyACM0') // the one that works comes first
    await expect(panel).toContainText('This replaces the program on the board')
    await page.screenshot({ path: 'test-results/code-upload.png' })
    await panel.getByLabel('Board').selectOption('/dev/ttyUSB0')
    await expect(panel.getByRole('alert')).toContainText('may not use')
    const go = panel.getByRole('button', { name: 'Upload', exact: true })
    await expect(go).toBeDisabled()
    await panel.getByLabel('Board').selectOption('/dev/ttyACM0')
    await go.click()
    await expect(panel).toContainText('it runs now')
    const { boards: [code] } = (await agent.call('firmware_get', { project_id: id, ref: 'U1' })).data as { boards: { revision: string }[] }
    expect(sent).toEqual([{ ref: 'U1', port: '/dev/ttyACM0', revision: code!.revision }]) // the starter was saved first
    await panel.getByRole('button', { name: 'Show what it prints' }).click()
    await expect(panel.getByTestId('board-serial')).toContainText('limit: 400')
    await expect(panel.getByTestId('serial-graph')).toContainText('light')
    await expect.poll(() => printed).toBeGreaterThan(90)
    await page.screenshot({ path: 'test-results/code-monitor.png' })
    await panel.getByLabel('Text for the board').fill('hello')
    await panel.getByRole('button', { name: 'Send' }).click()
    await expect(panel.getByRole('alert')).toContainText('is gone')
    expect(heard).toBe('hello\n')
    await panel.getByRole('button', { name: 'Stop reading' }).click()
    await expect(panel.getByTestId('board-serial')).toHaveCount(0)
    await page.getByRole('textbox', { name: 'Code of U1' }).press('Control+End')
    await page.keyboard.type('// new')
    await expect(panel).not.toContainText('it runs now') // the board has the older code
  })

  test('code: a display and a sensor answer, and Serial gets text', async ({ page }) => {
    const id = await newProject('Weather')
    await agent.call('bench_open', { project_id: id })
    const add = (part_id: string, x: number, y: number) => ({ op: 'add', part_id, x, y })
    const join = (a: string, b: string) => ({ op: 'connect', a, b })
    const operations: object[] = [
      add('arduino-uno-r3', 0, 0), add('oled-ssd1306-128x64-generic', 34, -10), add('adafruit-2652', 34, 12),
      join('U1.5V', 'DS1.VCC'), join('U1.5V', 'U2.VIN'), join('U1.A5', 'DS1.SDA'), join('U1.A4', 'DS1.SCL'), join('U1.A4', 'U2.SDI'), join('U1.A5', 'U2.SCK'),
      ...['U1', 'DS1', 'U2'].map((ref) => ({ op: 'ground', pin: `${ref}.GND` })),
    ]
    expect((await agent.call('bench_edit', { project_id: id, operations })).ok).toBe(true)
    await page.goto(`${BASE}/?project=${id}`)
    await openTab(page, 'Code')
    const wiring = page.getByRole('region', { name: 'Displays and sensors' })
    await expect(wiring).toContainText('DS1 OLED display 0x3C')
    await expect(wiring).toContainText('SDA and SCL are swapped')
    // Put the display's wires right. The page follows.
    const nets = (await agent.call('bench_open', { project_id: id })).data.circuit.nets as { name: string; pins: { ref: string; pin: string }[] }[]
    const net = (pin: string) => nets.find((n) => n.pins.some((p) => `${p.ref}.${p.pin}` === pin))!.name
    const again = [{ op: 'cut', net: net('DS1.SDA'), pins: ['DS1.SDA'] }, { op: 'cut', net: net('DS1.SCL'), pins: ['DS1.SCL'] }, join('U1.A4', 'DS1.SDA'), join('U1.A5', 'DS1.SCL')]
    expect((await agent.call('bench_edit', { project_id: id, operations: again })).ok).toBe(true)
    await expect(wiring).not.toContainText('swapped')
    const code = await readFile(new URL('../../../../packages/tools/forge_tools/example_code/weather_station.ino', import.meta.url), 'utf8')
    expect((await agent.call('firmware_set', { project_id: id, ref: 'U1', code })).ok).toBe(true)
    await expect(page.getByRole('textbox', { name: 'Code of U1' })).toContainText('A small weather station')
    await page.getByRole('button', { name: 'Run code' }).click()
    const runner = page.getByTestId('code-run')
    await runner.getByLabel('Run for').fill('3')
    await runner.getByLabel('U2 Temperature at the start').fill('21.5')
    await runner.getByLabel('U2 Temperature later').fill('99')
    await expect(runner.getByRole('alert')).toContainText('from -40 to 85 °C')
    await runner.getByLabel('U2 Temperature later').fill('-7.4')
    await runner.getByLabel('U2 Temperature changes at').fill('1.2')
    await runner.getByLabel('Text 1 for Serial').fill('f')
    await runner.getByLabel('Text 1 is sent at').fill('2')
    await page.screenshot({ path: 'test-results/code-display-form.png' })
    await runner.getByRole('button', { name: 'Start' }).click()
    const ran = runner.getByText('It ran for 3 s.').or(runner.getByText('needs the free program arduino-cli'))
    await expect(ran).toBeVisible({ timeout: 60_000 })
    if (await runner.getByText('It ran for 3 s.').isVisible()) { // arduino-cli is optional
      await expect(page.getByTestId('bus-parts')).toContainText('It answered at 0x3C.')
      await expect(page.getByTestId('serial')).toHaveText(/21\.50 C\s+21\.50 C.*-7\.40 C.*18\.68 F/s)
      const screen = runner.getByRole('img', { name: 'DS1, the OLED display' })
      const lit = async () => Number(await screen.getAttribute('data-lit'))
      const time = runner.getByRole('slider', { name: 'Time' })
      const seek = async (t: number) => { await time.fill(String(t)); await expect(runner.getByTestId('time')).toContainText('of 3.00 s') }
      await seek(0)
      await expect.poll(lit).toBe(0)
      await seek(0.9)
      await expect.poll(lit).toBeGreaterThan(500)
      const warm = await lit()
      await page.screenshot({ path: 'test-results/code-display.png' })
      await seek(2.9)
      await expect.poll(lit).not.toBe(warm)
      const editor = page.getByRole('textbox', { name: 'Code of U1' }) // the space bar also plays, but not while typing
      await editor.press('Control+End')
      await editor.pressSequentially('// a b')
      await expect(editor).toContainText('// a b')
      await runner.getByRole('button', { name: 'Watch it in the circuit' }).click()
      await expect(page.getByRole('img', { name: 'DS1, the OLED display' })).toBeVisible()
      await page.waitForTimeout(3000)
      await page.screenshot({ path: 'test-results/code-display-watch.png' })
    }
  })
})

test('G1: request changes, approve, then reopen', async ({ page }) => {
  const id = await newProject('Gate')
  await page.goto(`${BASE}/?project=${id}`)
  await propose(id, 'First try')
  const card = page.getByTestId('gate-card')
  await expect(card).toContainText('First try')
  await page.getByRole('button', { name: 'Request changes…' }).click()
  await page.getByLabel('What should change?').fill('Quieter, please')
  await page.getByRole('button', { name: 'Request changes', exact: true }).click()
  await expect(card).toBeHidden()
  expect(await latest(id)).toMatchObject({ decision: 'reject', feedback: 'Quieter, please' })

  await propose(id, 'Second try')
  await card.getByRole('radio', { name: /Screw slider/ }).check()
  await card.getByRole('button', { name: 'Approve concept' }).click()
  await expect(card).toBeHidden()
  expect(await latest(id)).toMatchObject({ decision: 'approve', option_id: 'b' })
  expect(await project(id)).toMatchObject({ stage: 'ELECTRONICS_DESIGN' })

  await page.getByRole('button', { name: 'Concept' }).click()
  await page.getByRole('button', { name: 'Reopen concept' }).click()
  await expect(page.getByText('You reopened Concept')).toBeVisible()
  expect(await project(id)).toMatchObject({ stage: 'CONCEPT', approved_gates: {} })
})

test.describe('stale proposal', () => {
  test.use({ allowErrors: [/status of 409/] })
  test('a decision on a replaced proposal is refused, and the page says so', async ({ page }) => {
    const id = await newProject('Stale')
    await page.goto(`${BASE}/?project=${id}`)
    const old = await propose(id, 'Old layout')
    await expect(page.getByTestId('gate-card')).toContainText('Old layout')
    // Hold the click's request until the proposal has been rejected elsewhere and replaced.
    await page.route('**/decision', async (route) => {
      const res = await fetch(`${BASE}/api/projects/${id}/gates/G1/decision`, {
        method: 'POST', headers: { 'content-type': 'application/json' },
        body: JSON.stringify({ decision: 'reject', proposal_id: old, feedback: 'From another window' }),
      })
      expect(res.status).toBe(200)
      await propose(id, 'New layout')
      await route.continue()
    })
    await page.getByRole('button', { name: 'Approve concept' }).click()
    await expect(page.getByTestId('stale-notice')).toContainText('Your decision on “Old layout” wasn’t saved')
    await expect(page.getByTestId('gate-card')).toContainText('New layout')
    expect(await project(id)).toMatchObject({ stage: 'AWAITING_APPROVAL', approved_gates: {} })
  })
})

test('requirement edits go through the tool endpoint', async ({ page }) => {
  const id = await newProject('Edits')
  await agent.call('requirements_set', { project_id: id, requirements: [requirement] })
  await page.goto(`${BASE}/?project=${id}`)
  await page.getByRole('button', { name: 'Edit', exact: true }).click()
  await page.getByLabel('Target of R1').fill('0.5 kg')
  const [request] = await Promise.all([
    page.waitForRequest((r) => r.method() === 'POST'), page.getByRole('button', { name: 'Save requirements' }).click(),
  ])
  expect(request.url()).toContain(`/api/projects/${id}/tools/requirements_set`)
  await expect(page.getByRole('cell', { name: 'At least 0.5 kg' })).toBeVisible()
})

test('M1: after G1 the reference circuit appears part by part, and its real currents drive the dots', async ({ page }) => {
  test.setTimeout(180_000)
  const { stdout } = await promisify(execFile)(join(BIN, 'python'), [join(import.meta.dirname, 'reference.py')])
  const design = JSON.parse(stdout) as { requirements: object[]; build: { name: string; args: Record<string, unknown> }[]; run: Record<string, unknown> }
  const id = await newProject('Reference')
  const ok = async (name: string, args: object) => { const r = await agent.call(name, { project_id: id, ...args }); expect(r.ok, name).toBe(true); return r.data }
  await ok('requirements_set', { requirements: design.requirements })
  await page.goto(`${BASE}/?project=${id}`)
  await propose(id, 'Layouts')
  await page.getByTestId('gate-card').getByRole('button', { name: 'Approve concept' }).click()
  await expect(page.getByTestId('gate-card')).toBeHidden()

  await openCircuit(page)
  const parts = page.locator('[data-ref]')
  const nets = new Set<string>()
  let count = 0
  for (const { name, args } of design.build) {
    await ok(name, args)
    if (name === 'circuit_add_component') {
      await expect(parts).toHaveCount(++count)
      if (count === 3) await expect(page.locator('.part-build')).not.toHaveCount(0) // it draws itself while the agent works
    }
    if (name === 'circuit_connect') {
      nets.add(args.net as string)
      await expect(page.locator(`[data-net="${args.net as string}"]`).first()).toBeAttached()
    }
  }
  expect([count, nets.size]).toEqual([13, 12])
  await expect(parts).toHaveCount(13) // arranging sends every part again

  const { run } = await ok('spice_run', design.run)
  await openCircuit(page, 'Recordings')
  await expect(page.getByTestId('transport')).toHaveAttribute('data-run', run.id)
  await expect(page.getByText(/no current data/)).toHaveCount(0)
  await page.getByRole('log').getByRole('button', { name: new RegExp(run.title) }).click()
  const details = page.getByTestId('run-details')
  for (const c of run.checks) await expect(details).toContainText(c.name)
  for (const a of run.assumptions) await expect(details).toContainText(a)
  await expect(page.getByTestId('scope-A')).toContainText('M2 VCC') // its supply pin, not the signal pin that comes first
  await page.screenshot({ path: test.info().outputPath('m1.png') })

  // The drawn dots come from this model. Compare it with the recorded pin currents, not with itself.
  const log = (await readFile(join(server.projectDir(id), 'events.jsonl'), 'utf8')).trim().split('\n').map((l) => JSON.parse(l) as ForgeEvent)
  const batches = log.flatMap((e) => (e.type === 'sim.frame_batch' ? [e.data] : []))
  const frames = new RunFrames(run.id, run.kind, batches[0]!.channels, batches[0]!.t0, batches[0]!.dt)
  for (const b of batches) frames.append(b)
  const layout = layoutCircuit(applyEvents(initialState(), log).circuit)
  const model = new FlowModel(layout, frames)
  expect(model.unknown).toBe(0)
  const has = (ch: string) => frames.index.has(ch)
  const peak = Math.max(...frames.range('I(').map(Math.abs))
  let moving = 0
  for (const t of [0.2, 0.5, 0.9].map((f) => f * frames.duration)) {
    layout.routes.forEach((r, n) => {
      for (const p of r.pins) {
        const term = pinTerm(layout.byRef.get(p.ref)!.c, p.pin, has)!
        const into = term.sign * frames.value(term.channel, t)
        let drawn = 0
        for (const f of model.nets[n]!.pieces) {
          if (f.piece.a.x === p.x && f.piece.a.y === p.y) drawn -= model.current(f, t)
          if (f.piece.b.x === p.x && f.piece.b.y === p.y) drawn += model.current(f, t)
        }
        expect(Math.abs(drawn - into), `${p.ref}.${p.pin} on ${r.net.name}`).toBeLessThan(peak * 1e-3)
        if (Math.abs(into) > peak * 0.01) { moving++; expect(Math.sign(dotVelocity(drawn, peak))).toBe(Math.sign(into)) }
      }
    })
  }
  expect(moving).toBeGreaterThan(20)
})

test.describe('server restart', () => {
  test.use({ allowErrors: [/WebSocket connection to|Failed to load resource/] })
  test('the page catches up after the server restarts', async ({ page }) => {
    test.setTimeout(START_MS + 60_000)
    const id = await newProject('Restart')
    await page.goto(`${BASE}/?project=${id}`)
    await expect(page.getByTestId('connection')).toHaveText('Live')
    await server.stop()
    await expect(page.getByTestId('connection')).toHaveAttribute('data-state', 'reconnecting')
    await agent.call('requirements_set', { project_id: id, requirements: [requirement] }) // while the UI is offline
    const before = await lastSeq(page)
    await server.start()
    await expect(page.getByTestId('connection')).toHaveAttribute('data-state', 'open', { timeout: 20_000 })
    await expect.poll(() => lastSeq(page)).toBeGreaterThan(before)
    await expect(page.getByTestId('tool-call').filter({ hasText: 'Set requirements' })).toHaveCount(1)
    await expect(page.getByTestId('tool-call').filter({ hasText: 'Create project' })).toHaveCount(1)
  })
})
