// The whole pan-tilt design, from requirements to the last gate: a real agent process over MCP, a real `forge serve`,
// and a user who approves every gate in the browser. The agent waits after each call, so the page is checked as it goes.
import { Agent, type Step } from './agent'
import { expect, openCircuit, openTab, painted, test } from './helpers'
import { BASE, ForgeServer, START_MS } from './server'

let server: ForgeServer
let agent: Agent | undefined
test.beforeAll(async () => { test.setTimeout(START_MS + 60_000); server = await ForgeServer.create(); await server.start() })
test.afterAll(async () => { agent?.stop(); await server?.remove() })

test('a design goes from requirements through G4, live', async ({ page }) => {
  test.setTimeout(420_000)
  await page.goto(BASE)
  await page.getByLabel('Project name').fill('Journey')
  const [created] = await Promise.all([
    page.waitForResponse((r) => r.request().method() === 'POST' && r.url() === `${BASE}/api/projects`),
    page.getByRole('button', { name: 'Create project' }).click(),
  ])
  const { id } = (await created.json()) as { id: string }
  agent = await Agent.start(server, 'script', id)
  await expect(page.getByTestId('connection')).toHaveText('Live')

  const card = page.getByTestId('gate-card')
  const log = page.getByRole('log')
  const shot = (name: string) => page.screenshot({ path: test.info().outputPath(`${name}.png`) })
  const seen = { parts: 0, nets: new Set<string>(), instances: 0, runs: [] as string[], gates: [] as string[] }

  const check: Record<string, (s: Step) => Promise<void>> = {
    requirements_set: async (s) => { await expect(page.locator('main').getByText(s.args.requirements[0].text as string).first()).toBeVisible() },
    circuit_add_component: async () => {
      if (!seen.parts) await openCircuit(page)
      await expect(page.locator('[data-ref]')).toHaveCount(++seen.parts)
    },
    circuit_connect: async (s) => {
      seen.nets.add(s.args.net as string)
      await expect(page.locator(`[data-net="${s.args.net as string}"]`).first()).toBeAttached()
    },
    spice_run: async (s) => {
      await openCircuit(page, 'Recordings')
      await expect(page.getByTestId('transport')).toHaveAttribute('data-run', s.data.run.id as string)
    },
    assembly_add_part: async () => {
      if (!seen.instances) await openTab(page, '3D model')
      await expect(page.getByTestId('cad-scene')).toHaveAttribute('data-instances', String(++seen.instances))
    },
    assembly_check_interference: async () => { await expect(page.getByTestId('overlaps')).toHaveCount(0) },
    mjsim_run_scenario: async (s) => {
      const { title, verdict } = s.data.run as { title: string; verdict: string }
      seen.runs.push(`${title}: ${verdict}`)
      await openTab(page, 'Motion sim')
      const picker = page.getByRole('combobox', { name: 'Run', exact: true })
      await picker.selectOption({ value: s.data.run.id as string })
      const pane = page.getByTestId('motion-pane')
      await expect(pane).toHaveAttribute('aria-label', title)
      await expect.poll(() => painted(page, '[aria-label^="Motion replay"] canvas')).toBeGreaterThan(0.05)
      const gauge = pane.getByTestId('gauge-tilt_motor')
      if (verdict === 'fail') {
        await page.getByRole('button', { name: 'Pause' }).click()
        await page.getByTestId('marker').first().click()
        await expect(gauge).toHaveAttribute('data-over', 'true')
        await expect(page.getByTestId('stall-note')).toContainText('stalls')
        await shot('stall')
      } else {
        await expect(page.getByTestId('marker')).toHaveCount(0)
        await expect(gauge).toHaveAttribute('data-over', 'false')
      }
      if (title === '3:1 gears') {
        await page.getByRole('button', { name: 'Compare runs' }).click()
        await expect(pane).toHaveCount(2)
        await expect(pane.filter({ hasText: 'Direct drive' })).toContainText('Failed')
        await shot('compare')
        await page.getByRole('button', { name: 'Stop comparing' }).click()
      }
    },
  }
  const approve: Record<string, { button: string; evidence: number; look: () => Promise<void> }> = {
    G1: { button: 'Approve concept', evidence: 0, look: async () => { await expect(card.getByRole('radio', { name: /Stepper pan, servo tilt/ })).toBeChecked() } },
    G2: { button: 'Approve circuit', evidence: 1, look: async () => { expect([seen.parts, seen.nets.size]).toEqual([13, 12]) } },
    G3: { button: 'Approve mechanism', evidence: 4, look: async () => {
      await openTab(page, 'Mechanism')
      await expect(page.getByTestId('tradeoff-card')).toHaveCount(2)
      await expect(page.getByTestId('tradeoff-card').filter({ hasText: 'Recommended' })).toContainText('Stepper and servo, direct drive')
      await expect(page.getByTestId('radar').locator('svg polygon[fill-opacity]')).toHaveCount(2)
      const cut = await page.getByTestId('radar').locator('svg').evaluate((svg) => {
        const box = svg.getBoundingClientRect()
        return [...svg.querySelectorAll('text')].filter((t) => { const r = t.getBoundingClientRect(); return r.left < box.left || r.right > box.right }).map((t) => t.textContent)
      })
      expect(cut).toEqual([])
    } },
    G4: { button: 'Approve final design', evidence: 1, look: async () => {
      expect(seen.runs).toEqual(['Direct drive: fail', '3:1 gears: pass', 'Final design: pass'])
      expect(seen.instances).toBeGreaterThan(10)
      await openTab(page, '3D model')
      await expect.poll(() => painted(page, '[data-testid=cad-scene] canvas')).toBeGreaterThan(0.05)
    } },
  }

  for (let step = await agent.next(); !step.done; step = await agent.next()) {
    if (step.called) { await check[step.called]?.(step); continue }
    const gate = step.gate!
    const a = approve[gate]!
    await expect(card).toBeVisible()
    await a.look()
    await expect(card.getByRole('listitem').filter({ hasText: 'Passed' }).or(card.getByRole('listitem').filter({ hasText: 'Done' }))).toHaveCount(a.evidence)
    await shot(gate)
    await card.getByRole('button', { name: a.button }).click()
    await expect(card).toBeHidden()
    seen.gates.push(gate)
  }
  expect(seen.gates).toEqual(['G1', 'G2', 'G3', 'G4'])
  await expect(log.getByText(/^You approved/)).toHaveCount(4)
  const project = (await (await fetch(`${BASE}/api/projects/${id}`)).json()) as { stage: string; approved_gates: object }
  expect(project.stage).toBe('OUTPUTS')
  expect(Object.keys(project.approved_gates)).toEqual(['G1', 'G2', 'G3', 'G4'])
  await shot('done')

  // The user changes the approved circuit by hand, which needs a new approval.
  await openCircuit(page)
  await expect(page.locator('[data-ref]')).toHaveCount(13)
  await page.locator('[data-ref]').last().locator('text').first().click()
  await page.getByRole('button', { name: 'Turn' }).click()
  await page.getByRole('button', { name: 'Use as the design' }).click()
  await page.getByRole('dialog').getByRole('button', { name: 'Reopen circuit' }).click()
  await expect(page.getByText('Your draft is now the design')).toBeVisible()
  await expect(log.getByText('You reopened Circuit')).toBeVisible()
})
