import { expect, test } from './helpers'

const card = '[data-testid=gate-card]'

test('approving sends the chosen option and moves to the next stage', async ({ page }) => {
  await page.goto('/?mock=1&until=G1&speed=8')
  await page.getByRole('radio', { name: /L-bracket mount/ }).check()
  await page.getByRole('button', { name: 'Approve concept' }).click()
  await expect(page.getByText('You approved Mount layout')).toBeVisible()
  await expect(page.locator(card)).toContainText('Control and motor circuit')
  await page.getByRole('tab', { name: 'Requirements' }).click()
  await expect(page.getByTestId('concept-card').filter({ hasText: 'L-bracket mount' })).toContainText('Your choice')
})

test('requesting changes needs feedback, and brings a revised proposal', async ({ page }) => {
  await page.goto('/?mock=1&until=G1')
  await page.getByRole('button', { name: 'Request changes…' }).click()
  const send = page.getByRole('button', { name: 'Request changes', exact: true })
  await expect(send).toBeDisabled()
  await page.getByLabel('What should change?').fill('   ')
  await expect(send).toBeDisabled()
  await page.getByLabel('What should change?').fill('Make it shorter')
  await send.click()
  await expect(page.getByText('You asked for changes to Mount layout')).toBeVisible()
  await expect(page.locator(card)).toContainText('Revised after your feedback: “Make it shorter”')
})

test('evidence links open the run in the right view', async ({ page }) => {
  await page.goto('/?mock=1&until=G2')
  await page.locator(card).getByRole('button', { name: /Motor start, no capacitor/ }).click()
  await expect(page.getByRole('tab', { name: 'Circuit', exact: true })).toHaveAttribute('aria-selected', 'true')
  await expect(page.getByLabel('Run', { exact: true })).toHaveValue('spice-1')
  await expect(page.getByTestId('run-details')).toContainText('The supply dips while both motors draw starting current.')

  await page.goto('/?mock=1&until=G3')
  await page.locator(card).getByRole('button', { name: /Tilt axis load torque/ }).click()
  await expect(page.getByTestId('run-details')).toContainText('T = F · r')

  await page.goto('/?mock=1&until=G4')
  await page.locator(card).getByRole('button', { name: /Direct drive/ }).click()
  await expect(page.getByRole('tab', { name: 'Motion sim' })).toHaveAttribute('aria-selected', 'true')
  await expect(page.getByLabel('Run', { exact: true })).toHaveValue('motion-1')
})

test('reopening an earlier stage withdraws the waiting proposal', async ({ page }) => {
  await page.goto('/?mock=1&until=G3')
  const steps = page.getByRole('list', { name: 'Progress' })
  await steps.getByRole('button', { name: 'Concept' }).click()
  await page.getByLabel('What should change? (optional)').fill('Lower camera')
  await page.getByRole('button', { name: 'Reopen concept' }).click()
  await expect(page.getByRole('dialog')).toBeHidden()
  await expect(page.getByText('You reopened Concept')).toBeVisible()
  await expect(steps.getByRole('button', { name: /Circuit/ })).toBeDisabled()
  await expect(steps.getByRole('button', { name: /Mechanism.*out of date/ })).toBeVisible()
  await expect(page.locator(card)).toContainText('Mount layout')
})
