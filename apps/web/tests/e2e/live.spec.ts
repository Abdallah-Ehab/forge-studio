// Against a real `forge serve` (which serves the built UI) and a real agent process over MCP stdio.
import { execFile, spawn } from 'node:child_process'
import { readFile } from 'node:fs/promises'
import { join } from 'node:path'
import { createInterface } from 'node:readline'
import { promisify } from 'node:util'
import { dotVelocity, FlowModel } from '../../src/lib/flow'
import { RunFrames } from '../../src/lib/frames'
import { layoutCircuit, pinTerm } from '../../src/lib/graph'
import { applyEvents, initialState } from '../../src/state/reducer'
import type { ForgeEvent } from '../../src/types/forge'
import { expect, lastSeq, openTab, test } from './helpers'
import { BASE, BIN, ForgeServer } from './server'

type Result = { ok: boolean; data: Record<string, any> } // eslint-disable-line

let server: ForgeServer
let agent: Agent

class Agent {
  private readonly proc = spawn(join(BIN, 'python'), [join(import.meta.dirname, 'agent.py')], { env: server.env, stdio: ['pipe', 'pipe', 'ignore'] })
  private readonly lines = createInterface({ input: this.proc.stdout! })[Symbol.asyncIterator]()
  async read(): Promise<Result> {
    const { value, done } = await this.lines.next()
    if (done) throw new Error('the agent process ended')
    return JSON.parse(value) as Result
  }
  async call(name: string, args: Record<string, unknown> = {}): Promise<Result> {
    this.proc.stdin!.write(`${JSON.stringify({ name, args })}\n`)
    return this.read()
  }
  stop(): void { this.proc.stdin!.end(); this.proc.kill() }
}

test.beforeAll(async () => {
  server = await ForgeServer.create()
  await server.start()
  agent = new Agent()
  await agent.read()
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

  await openTab(page, 'Schematic')
  const parts = page.locator('[data-ref]')
  const nets = new Set<string>()
  let count = 0
  for (const { name, args } of design.build) {
    await ok(name, args)
    if (name === 'circuit_add_component') await expect(parts).toHaveCount(++count)
    if (name === 'circuit_connect') {
      nets.add(args.net as string)
      await expect(page.locator(`[data-net="${args.net as string}"]`).first()).toBeAttached()
    }
  }
  expect([count, nets.size]).toEqual([13, 12])
  await expect(parts).toHaveCount(13) // arranging sends every part again

  const { run } = await ok('spice_run', design.run)
  await openTab(page, 'Circuit sim')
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
