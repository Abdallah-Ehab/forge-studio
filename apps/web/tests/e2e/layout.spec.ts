// Panes that can be resized, and graphs that can be zoomed and given other signals.
import { expect, openCircuit, test } from './helpers'

const mock = (until: string, extra = '') => `/?mock=1&until=${until}${extra}`

test('panes are resized by dragging and by keyboard, and keep their size', async ({ page }) => {
  await page.goto(mock('G2'))
  await openCircuit(page, 'Recordings')
  const width = (label: string) => page.getByRole('complementary', { name: label }).evaluate((el) => Math.round(el.getBoundingClientRect().width))
  const handle = page.getByRole('separator', { name: 'Width of the agent panel' })
  const before = await width('Agent')
  const box = (await handle.boundingBox())!
  await page.mouse.move(box.x, 400)
  await page.mouse.down()
  await page.mouse.move(box.x - 60, 400, { steps: 4 })
  await page.mouse.up()
  expect(await width('Agent')).toBe(before - 60)

  await page.screenshot({ path: 'test-results/narrow.png' })
  const inspector = await width('Inspector')
  await page.getByRole('separator', { name: 'Width of the inspector' }).focus()
  await page.keyboard.press('ArrowLeft')
  expect(await width('Inspector')).toBe(inspector + 16)

  const graph = async () => Math.round((await page.getByTestId('scope-V').boundingBox())!.height)
  const small = await graph()
  await page.getByRole('separator', { name: 'Height of the graphs' }).focus()
  await page.keyboard.press('Shift+ArrowUp')
  await page.keyboard.press('Shift+ArrowUp')
  await expect.poll(graph).toBeGreaterThan(small + 50)

  const names = async (id: string) => page.getByTestId(id).locator('> div').first().evaluate((el) => Math.round(el.getBoundingClientRect().width))
  const wide = await names('scope-V')
  const line = (await page.getByTestId('scope-A').getByRole('separator', { name: 'Width of the signal names' }).boundingBox())!
  await page.mouse.move(line.x, line.y + 30)
  await page.mouse.down()
  await page.mouse.move(line.x + 90, line.y + 30, { steps: 4 })
  await page.mouse.up()
  expect([await names('scope-V'), await names('scope-A')]).toEqual([wide + 90, wide + 90]) // both graphs stay lined up

  await page.reload()
  expect(await width('Agent')).toBe(before - 60)
  await page.mouse.dblclick((await handle.boundingBox())!.x, 400)
  expect(await width('Agent')).toBe(before)
})

test('graphs: choose signals, set the scale and zoom', async ({ page }) => {
  await page.goto(mock('G2'))
  await openCircuit(page, 'Recordings')
  await page.getByRole('button', { name: 'Pause' }).click()
  const volts = page.getByTestId('scope-V')
  const shown = volts.getByRole('button', { name: 'Remove V(PAN_A)' })
  await expect(shown).toHaveCount(0)
  await volts.getByRole('button', { name: 'Voltage graph settings' }).click()
  const menu = page.getByRole('dialog', { name: 'Voltage graph settings' })
  await menu.getByRole('checkbox', { name: 'PAN_A' }).check()
  await expect(shown).toHaveCount(1)
  await menu.getByRole('checkbox', { name: 'PAN_A' }).uncheck()
  await expect(shown).toHaveCount(0)
  await menu.getByRole('checkbox', { name: 'Fit to the signals' }).uncheck()
  await menu.getByRole('textbox', { name: 'Highest value' }).fill('-99')
  await expect(menu).toContainText('must be lower')
  await menu.getByRole('textbox', { name: 'Highest value' }).fill('30')
  await expect(menu).not.toContainText('must be lower')
  await page.screenshot({ path: 'test-results/graph-menu.png' })
  await page.keyboard.press('Escape')
  await expect(menu).toBeHidden()

  const plot = volts.locator('.u-over')
  const box = (await plot.boundingBox())!
  const all = volts.getByRole('button', { name: 'Show all' })
  await expect(all).toHaveCount(0)
  const time = await page.getByTestId('time').textContent()
  await page.mouse.move(box.x + box.width * 0.3, box.y + 20)
  await page.mouse.down()
  await page.mouse.move(box.x + box.width * 0.6, box.y + 20, { steps: 5 })
  await page.mouse.up()
  await expect(all).toBeVisible()
  await expect(page.getByTestId('scope-A').getByRole('button', { name: 'Show all' })).toBeVisible() // both follow
  await expect(page.getByTestId('time')).toHaveText(time!) // selecting isn't a click
  await page.screenshot({ path: 'test-results/graph-zoom.png' })
  await all.click()
  await expect(all).toHaveCount(0)
  await page.mouse.move(box.x + box.width / 2, box.y + 20)
  await page.mouse.wheel(0, -300)
  await expect(all).toBeVisible()
  await plot.dblclick()
  await expect(all).toHaveCount(0)
})
