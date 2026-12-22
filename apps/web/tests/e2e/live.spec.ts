// Against a real `forge serve` (which serves the built UI) and a real agent process over MCP stdio.
import { spawn, type ChildProcess } from 'node:child_process'
import { mkdtemp, rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { createInterface } from 'node:readline'
import { expect, lastSeq, test } from './helpers'

const PORT = 5185
const BASE = `http://127.0.0.1:${PORT}`
const BIN = join(import.meta.dirname, '../../../../.venv/bin')
type Result = { ok: boolean; data: Record<string, any> } // eslint-disable-line

let dir: string
let env: NodeJS.ProcessEnv
let server: ChildProcess
let agent: Agent

class Agent {
  private readonly proc = spawn(join(BIN, 'python'), [join(import.meta.dirname, 'agent.py')], { env, stdio: ['pipe', 'pipe', 'ignore'] })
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

const exited = (p: ChildProcess) => new Promise<void>((done) => { if (p.exitCode !== null || p.signalCode) done(); else p.once('exit', () => done()) })
async function serve(): Promise<void> {
  server = spawn(join(BIN, 'forge'), ['serve', '--port', String(PORT)], { env, stdio: 'ignore' })
  await expect.poll(() => fetch(`${BASE}/api/projects`).then((r) => r.status, () => 0), { timeout: 30_000 }).toBe(200)
}
async function stopServer(): Promise<void> { server.kill(); await exited(server) }

test.beforeAll(async () => {
  dir = await mkdtemp(join(tmpdir(), 'forge-live-'))
  // The signing key goes in the temp folder too, so tests never touch the user's.
  env = { ...process.env, FORGE_PROJECTS_DIR: join(dir, 'projects'), FORGE_CONFIG_DIR: join(dir, 'config') }
  await serve()
  agent = new Agent()
  await agent.read()
})
test.afterAll(async () => {
  agent?.stop()
  if (server) await stopServer()
  await rm(dir, { recursive: true, force: true })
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

test.describe('server restart', () => {
  test.use({ allowErrors: [/WebSocket connection to|Failed to load resource/] })
  test('the page catches up after the server restarts', async ({ page }) => {
    const id = await newProject('Restart')
    await page.goto(`${BASE}/?project=${id}`)
    await expect(page.getByTestId('connection')).toHaveText('Live')
    await stopServer()
    await expect(page.getByTestId('connection')).toHaveAttribute('data-state', 'reconnecting')
    await agent.call('requirements_set', { project_id: id, requirements: [requirement] }) // while the UI is offline
    const before = await lastSeq(page)
    await serve()
    await expect(page.getByTestId('connection')).toHaveAttribute('data-state', 'open', { timeout: 20_000 })
    await expect.poll(() => lastSeq(page)).toBeGreaterThan(before)
    await expect(page.getByTestId('tool-call').filter({ hasText: 'Set requirements' })).toHaveCount(1)
    await expect(page.getByTestId('tool-call').filter({ hasText: 'Create project' })).toHaveCount(1)
  })
})
