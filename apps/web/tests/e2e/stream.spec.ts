import { expect, lastSeq, test } from './helpers'

type Mock = { log: { seq: number; type: string }[]; dropConnections(): void }

test('the mock stream renders live in the activity feed', async ({ page }) => {
  await page.goto('/?mock=1&speed=4')
  await expect(page.getByTestId('connection')).toHaveText('Live')
  await expect(page.getByRole('heading', { level: 1 })).toHaveText('Pan-tilt camera mount')
  await expect(page.getByTestId('tool-call').filter({ hasText: 'Set requirements' })).toBeVisible()
  await expect(page.getByTestId('gate-card')).toContainText('Mount layout')
})

test('a dropped connection resumes from the last event without duplicates', async ({ page }) => {
  await page.goto('/?mock=1&until=G1&speed=6')
  await page.getByRole('button', { name: 'Approve concept' }).click()
  const calls = page.getByTestId('tool-call')
  await expect.poll(() => calls.count()).toBeGreaterThan(8)
  for (let i = 0; i < 2; i++) {
    const before = await lastSeq(page)
    await page.evaluate(() => (window as unknown as { forgeMock: Mock }).forgeMock.dropConnections())
    await expect(page.getByTestId('connection')).toHaveAttribute('data-state', 'reconnecting')
    await expect(page.getByTestId('connection')).toHaveAttribute('data-state', 'open')
    await expect.poll(() => lastSeq(page)).toBeGreaterThan(before)
  }
  await expect(page.getByTestId('gate-card')).toContainText('Control and motor circuit')
  const log = await page.evaluate(() => (window as unknown as { forgeMock: Mock }).forgeMock.log.map(({ seq, type }) => ({ seq, type })))
  expect(await lastSeq(page)).toBe(log.at(-1)!.seq)
  // One row per call: nothing lost while the connection was down, nothing shown twice.
  expect(await calls.count()).toBe(log.filter((e) => e.type === 'agent.tool_call').length)
  await expect(calls.filter({ hasText: 'J1, demo-usb-c-power' })).toHaveCount(1)
})
