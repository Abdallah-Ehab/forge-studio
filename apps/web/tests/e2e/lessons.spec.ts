// Learning by building: Forge measures the user's own circuit after each step.
import { execFileSync } from 'node:child_process'
import { expect, openTab, test } from './helpers'
import { BASE, ForgeServer, START_MS } from './server'

let server: ForgeServer
const HAS_ARDUINO = (() => { try { return execFileSync('arduino-cli', ['core', 'list']).includes('arduino:avr') } catch { return false } })()
test.beforeAll(async () => {
  test.setTimeout(START_MS + 30_000)
  server = await ForgeServer.create()
  await server.start()
})
test.afterAll(async () => { await server?.remove() })

test('the first lesson, from an empty table to a right resistor', async ({ page }) => {
  await page.goto(BASE)
  const list = page.getByRole('region', { name: 'Lessons' })
  await expect(list.getByRole('button')).toHaveCount(8)
  await page.screenshot({ path: 'test-results/lessons.png' })
  await list.getByRole('button', { name: /Light an LED/ }).click()
  const lesson = page.getByRole('region', { name: 'Lesson' })
  await expect(lesson).toContainText('add a USB-C supply')
  await expect(lesson.getByTestId('missing')).toHaveText('There is no supply yet.')

  await page.getByRole('tab', { name: 'Add parts' }).click()
  for (const [word, name] of [['usb', /USB-C/], ['resistor', /^Resistor/], ['red led', /5 mm red LED/]] as const) {
    await page.getByRole('searchbox', { name: 'Find a part' }).fill(word)
    await page.getByRole('button', { name }).first().click()
  }
  await expect(lesson).toContainText('Connect them in a circle') // it noticed by itself
  await lesson.getByRole('button', { name: 'Hint' }).click()
  await expect(lesson).toContainText('Drag from one pin')
  await page.screenshot({ path: 'test-results/lesson-step.png' })

  await lesson.getByRole('button', { name: 'Show me' }).click()
  await lesson.getByRole('button', { name: 'Replace my circuit?' }).click()
  await expect(lesson).toContainText('The light is still weak')
  await expect(lesson.getByTestId('missing')).toContainText('Now D1 has')
  await page.getByTestId('bench').locator('[data-ref=R1]').click()
  const value = page.getByRole('region', { name: 'Selected part R1' }).getByRole('textbox').first()
  await value.fill('250')
  await value.press('Enter')
  await expect(lesson).toContainText('Done! It works.')
  await page.waitForTimeout(800)
  await page.screenshot({ path: 'test-results/lesson-done.png' })
  await lesson.getByRole('button', { name: 'Next: Press for light' }).click()
  await expect(page.getByRole('region', { name: 'Lesson' })).toContainText('This light is always on')
})

test('a lesson with code runs the program, and an answer leaves it alone', async ({ page }) => {
  test.skip(!HAS_ARDUINO, 'needs arduino-cli with arduino:avr')
  test.setTimeout(90_000)
  await page.goto(BASE)
  await page.getByRole('region', { name: 'Lessons' }).getByRole('button', { name: /Your first program/ }).click()
  const lesson = page.getByRole('region', { name: 'Lesson' })
  await lesson.getByRole('button', { name: 'Show me' }).click()
  await lesson.getByRole('button', { name: 'Replace my circuit?' }).click()
  await expect(lesson).toContainText('Open the Code tab')
  await openTab(page, 'Code')
  await lesson.getByRole('button', { name: 'Check' }).click()
  await expect(lesson.getByTestId('missing')).toContainText('still dark', { timeout: 40_000 })
  await lesson.getByRole('button', { name: 'Show me' }).click()
  await expect(lesson).toContainText('Yours stays as it is')
  await page.screenshot({ path: 'test-results/lesson-code.png' })
  await expect(page.locator('.cm-content')).toContainText('your lines come here')
  await page.locator('.cm-content').fill('void setup() { pinMode(9, OUTPUT); }\nvoid loop() { digitalWrite(9, HIGH); }\n')
  await lesson.getByRole('button', { name: 'Check' }).click()
  await expect(lesson).toContainText('Now let it blink', { timeout: 40_000 })
})
