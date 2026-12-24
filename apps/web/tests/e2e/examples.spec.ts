// Starting from a ready-made circuit, without any AI, against a real server.
import { execFileSync } from 'node:child_process'
import type { Page } from '@playwright/test'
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

test('a ready-made circuit works at once, and says what to try', async ({ page }) => {
  await page.goto(BASE)
  const list = page.getByRole('region', { name: 'Examples' })
  await expect(list.getByRole('button')).toHaveCount(20)
  await page.screenshot({ path: 'test-results/examples.png', fullPage: true })
  await list.getByRole('button', { name: /My first light/ }).click()
  await expect(page.getByRole('tab', { name: 'Circuit' })).toHaveAttribute('aria-selected', 'true')
  await expect(page.getByTestId('about')).toContainText('Try this')
  await expect(page.locator('[data-ref=D1], [data-testid=part-D1]').first()).toBeVisible()
  await page.waitForTimeout(2500) // the circuit draws itself
  await page.screenshot({ path: 'test-results/example-light.png' })
  // Every part explains itself.
  await page.locator('[data-ref=D1]').click()
  const selected = page.getByRole('region', { name: 'Selected part D1' })
  await selected.getByText('About this part').click()
  await expect(selected).toContainText('Max current')
  await expect(selected.getByRole('link', { name: 'Open the data sheet' })).toHaveAttribute('href', /^https:/)
  await page.screenshot({ path: 'test-results/part-info.png' })
})

test('an example with code opens in the Code tab', async ({ page }) => {
  await page.goto(BASE)
  await page.getByRole('region', { name: 'Examples' }).getByRole('button', { name: /Traffic light/ }).click()
  await expect(page.getByTestId('about')).toContainText('hold SW1')
  await openTab(page, 'Code')
  await expect(page.locator('.cm-content')).toContainText('GREEN_TIME')
  await page.screenshot({ path: 'test-results/example-code.png' })
  // It is in the list of projects from now on.
  await page.goto(BASE)
  await expect(page.getByRole('button', { name: /^Traffic light with a button/ }).first()).toBeVisible()
})

test('a part that Forge lacks is added by hand and used', async ({ page }) => {
  await page.goto(BASE)
  await page.getByRole('region', { name: 'Examples' }).getByRole('button', { name: /My first light/ }).click()
  await page.getByRole('tab', { name: 'Add parts' }).click()
  await page.getByRole('button', { name: 'Add your own part…' }).click()
  const form = page.getByRole('dialog')
  await form.getByLabel('Name', { exact: true }).fill('Blue LED')
  await form.getByLabel('It works like').selectOption({ label: '5 mm red LED' })
  await form.getByLabel('Forward voltage').fill('3,1')
  await page.screenshot({ path: 'test-results/own-part.png' })
  await form.getByRole('button', { name: 'Save and add' }).click()
  await expect(form).toHaveCount(0)
  await expect(page.locator('[data-ref=D2]')).toBeVisible()
  await page.getByRole('searchbox', { name: 'Find a part' }).fill('blue')
  await expect(page.getByRole('button', { name: /^Blue LED/ })).toContainText('Your own part')

  await page.getByRole('button', { name: 'Add your own part…' }).click()
  await form.getByLabel('Name', { exact: true }).fill('Echo sensor')
  await form.getByRole('radio', { name: /Something else/ }).check()
  await form.getByLabel('Name of pin 3').fill('TRIG')
  await page.screenshot({ path: 'test-results/own-module.png' })
  await form.getByRole('button', { name: 'Save and add' }).click()
  await expect(page.locator('[data-pin="U1.TRIG"]')).toHaveCount(1)
})

test('projects are renamed and put away, and nothing is lost', async ({ page }) => {
  await page.goto(BASE)
  await page.getByRole('region', { name: 'Examples' }).getByRole('button', { name: /Light that fades out/ }).click()
  await expect(page.getByTestId('about')).toBeVisible()
  await page.goto(BASE)
  const list = page.getByRole('list', { name: 'Projects' })
  await list.getByLabel('Options for Light that fades out').click()
  await list.getByRole('button', { name: 'Rename' }).click()
  await list.getByLabel('New name').fill('Bedroom lamp')
  await list.getByRole('button', { name: 'Save' }).click()
  await expect(list.getByRole('button', { name: /^Bedroom lamp/ })).toBeVisible()
  await list.getByLabel('Options for Bedroom lamp').click()
  await page.screenshot({ path: 'test-results/project-menu.png' })
  await list.getByRole('button', { name: 'Put away' }).click()
  await expect(list.getByRole('button', { name: /^Bedroom lamp/ })).toHaveCount(0)
  await page.getByRole('button', { name: /Projects that you put away \(1\)/ }).click()
  await list.getByLabel('Options for Bedroom lamp').click()
  await list.getByRole('button', { name: 'Take it out again' }).click()
  await expect(page.getByRole('button', { name: /put away/ })).toHaveCount(0)
  await list.getByRole('button', { name: /^Bedroom lamp/ }).click()
  await expect(page.getByRole('heading', { name: 'Bedroom lamp' })).toBeVisible()
})

test.describe('everyday things', () => {
  test.use({ allowErrors: [/status of 4\d\d/] }) // a refused name plate or file

  test('a drawing from the computer becomes a part', async ({ page }) => {
    test.setTimeout(120_000)
    await page.goto(BASE)
    await page.getByLabel('Project name').fill('Cookie cutter')
    await page.getByRole('button', { name: 'Create project' }).click()
    await openTab(page, '3D model')
    await page.getByRole('button', { name: 'Start by hand' }).click()
    await page.getByRole('button', { name: 'Add a part…' }).click()
    const form = page.getByRole('form', { name: 'Add a part' })
    await form.getByLabel('Shape').selectOption('A file of your own')
    await expect(form.getByRole('button', { name: 'Add it' })).toBeDisabled()
    const star = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100"><path d="M50 3 L64 36 L98 38 L72 60 L81 95 L50 76 L19 95 L28 60 L2 38 L36 36 Z"/></svg>'
    await form.locator('input[type=file]').setInputFiles({ name: 'broken.svg', mimeType: 'image/svg+xml', buffer: Buffer.from('nothing') })
    await form.getByRole('button', { name: 'Add it' }).click()
    await expect(form.getByRole('alert')).toContainText('isn\'t an SVG drawing')
    await form.locator('input[type=file]').setInputFiles({ name: 'Star.svg', mimeType: 'image/svg+xml', buffer: Buffer.from(star) })
    await form.getByLabel('Width').fill('70')
    await form.getByLabel('Thickness').fill('12')
    await form.getByLabel('Wall (mm)').fill('1.2')
    await page.screenshot({ path: 'test-results/own-file-form.png' })
    await form.getByRole('button', { name: 'Add it' }).click()
    const part = page.getByRole('list', { name: 'Parts' }).getByRole('button', { name: 'Star' })
    await expect(part).toBeVisible({ timeout: 40_000 })
    await page.waitForTimeout(800)
    await page.screenshot({ path: 'test-results/own-file.png' })
  })

  test('a name plate with your own words', async ({ page }) => {
    test.setTimeout(120_000)
    await page.goto(BASE)
    await page.getByLabel('Project name').fill('Workshop')
    await page.getByRole('button', { name: 'Create project' }).click()
    await openTab(page, '3D model')
    await page.getByRole('button', { name: 'Start by hand' }).click()
    const form = page.getByRole('form', { name: 'Add a part' })
    const parts = page.getByRole('list', { name: 'Parts' })
    const add = async (shape: string, values: Record<string, string>) => {
      await page.getByRole('button', { name: 'Add a part…' }).click()
      await form.getByLabel('Shape').selectOption(shape)
      for (const [label, value] of Object.entries(values)) await form.getByLabel(label).fill(value)
      await form.getByRole('button', { name: 'Add it' }).click()
    }
    await add('name_plate', { Text: '电' })
    await expect(form.getByRole('alert')).toContainText('there are no letters for 电')
    await form.getByLabel('Text').fill('Zoë’s lab')
    await form.getByLabel('Hole diameter').fill('5')
    await form.getByRole('button', { name: 'Add it' }).click()
    await expect(parts.getByRole('listitem')).toHaveCount(1, { timeout: 30_000 })
    for (const [n, shape] of ['tray', 'wheel', 'knob', 'handle'].entries()) {
      await add(shape, shape === 'tray' ? { Columns: '3', Rows: '2' } : {})
      await expect(parts.getByRole('listitem')).toHaveCount(n + 2, { timeout: 30_000 })
    }
    await page.waitForTimeout(800)
    await page.screenshot({ path: 'test-results/everyday.png' })
  })
})

test('a drawn line becomes a vase', async ({ page }) => {
  test.setTimeout(120_000)
  await page.goto(BASE)
  await page.getByLabel('Project name').fill('Vase')
  await page.getByRole('button', { name: 'Create project' }).click()
  await openTab(page, '3D model')
  await page.getByRole('button', { name: 'Start by hand' }).click()
  await page.getByRole('button', { name: 'Add a part…' }).click()
  const form = page.getByRole('form', { name: 'Add a part' })
  await form.getByLabel('Shape').selectOption('Draw a shape')
  await expect(form.getByRole('button', { name: 'Add it' })).toBeDisabled()
  await form.getByRole('button', { name: 'Draw…' }).click()
  const pad = page.getByRole('dialog', { name: 'Draw a shape' })
  const sheet = (await pad.getByTestId('sketch-sheet').boundingBox())!
  const click = (x: number, y: number) => page.mouse.click(sheet.x + (x / 100) * sheet.width, sheet.y + (1 - y / 100) * sheet.height)
  // Half of a vase, seen from the side: outside up, inside down again.
  for (const [x, y] of [[0, 5], [25, 5], [38, 35], [16, 70], [24, 90], [20, 90], [12, 70], [33, 35], [22, 10], [0, 10]] as const) await click(x, y)
  await pad.getByLabel('Round, like on a potter’s wheel').check()
  await click(60, 60) // one too many
  await expect(pad.locator('circle')).toHaveCount(11)
  await page.keyboard.press('Control+z')
  await expect(pad.locator('circle')).toHaveCount(10)
  await page.screenshot({ path: 'test-results/sketch.png' })
  await pad.getByRole('button', { name: 'Use this shape' }).click()
  await expect(form.getByLabel('Width (mm)')).toHaveValue('38')
  await expect(form.getByLabel('Inner radius (mm)')).toHaveValue('0')
  await form.getByLabel('Name', { exact: true }).fill('Vase')
  await page.screenshot({ path: 'test-results/sketch-form.png' })
  await form.getByRole('button', { name: 'Add it' }).click()
  await expect(page.getByRole('list', { name: 'Parts' }).getByRole('button', { name: 'Vase' })).toBeVisible({ timeout: 40_000 })
  await page.waitForTimeout(800)
  await page.screenshot({ path: 'test-results/vase.png' })
})

test('two shapes become one part, and come apart again', async ({ page }) => {
  test.setTimeout(120_000)
  await page.goto(BASE)
  await page.getByLabel('Project name').fill('Pen holder')
  await page.getByRole('button', { name: 'Create project' }).click()
  await openTab(page, '3D model')
  await page.getByRole('button', { name: 'Start by hand' }).click()
  const parts = page.getByRole('list', { name: 'Parts' })
  const add = async (shape: string, name: string, sizes: Record<string, string>) => {
    await page.getByRole('button', { name: 'Add a part…' }).click()
    const form = page.getByRole('form', { name: 'Add a part' })
    await form.getByLabel('Shape').selectOption(shape)
    await form.getByLabel('Name', { exact: true }).fill(name)
    for (const [label, value] of Object.entries(sizes)) await form.getByLabel(label).fill(value)
    await form.getByRole('button', { name: 'Add it' }).click()
    await expect(parts.getByRole('button', { name })).toBeVisible({ timeout: 30_000 })
  }
  await add('box', 'Block', { Length: '50', Width: '50', Height: '40' })
  await add('cylinder', 'Pen', { Diameter: '14', Height: '80' })
  const place = page.getByRole('form', { name: 'Place' })
  for (const [axis, value] of [['X', '0'], ['Z', '5']] as const) {
    await place.getByLabel(`${axis} (mm)`).fill(value)
    await place.getByLabel(`${axis} (mm)`).press('Enter')
    await page.waitForTimeout(400)
  }
  await parts.getByRole('button', { name: 'Block' }).click()
  const combine = page.getByRole('region', { name: 'Combine' })
  await combine.getByLabel('With').selectOption('Pen')
  await combine.getByLabel('Room around it (mm)').fill('0,5')
  await page.screenshot({ path: 'test-results/combine-choose.png' })
  await combine.getByRole('button', { name: 'Cut it out' }).click()
  await expect(parts.getByRole('listitem')).toHaveCount(1, { timeout: 30_000 })

  // The hole still has a size, and the part follows it.
  const pen = page.getByRole('form', { name: 'Dimensions of Pen' })
  await pen.getByLabel('Diameter').fill('30')
  await pen.getByRole('button', { name: 'Change the part' }).click()
  await expect(pen.getByRole('status')).toContainText('Changed', { timeout: 30_000 })
  await page.waitForTimeout(800)
  await page.screenshot({ path: 'test-results/combine.png' })

  const edges = page.getByRole('region', { name: 'Edges' })
  await edges.getByLabel('Which edges').selectOption('Upright edges')
  await edges.getByLabel('Size of the edge').fill('6')
  await edges.getByRole('button', { name: 'Round' }).click()
  await expect(edges).toContainText('Upright edges: rounded, 6 mm', { timeout: 30_000 })
  await edges.getByLabel('Which edges').selectOption('Edges at the top')
  await edges.getByLabel('Size of the edge').fill('2')
  await edges.getByRole('button', { name: 'Bevel' }).click()
  await expect(edges).toContainText('Edges at the top: bevelled, 2 mm', { timeout: 30_000 })
  await page.waitForTimeout(800)
  await page.screenshot({ path: 'test-results/edges.png' })

  await page.getByRole('button', { name: 'Point and ask' }).click()
  const canvas = (await page.locator('[data-testid=cad-scene] canvas').boundingBox())!
  await page.mouse.click(canvas.x + canvas.width * 0.42, canvas.y + canvas.height * 0.62) // its front
  const card = page.getByTestId('spot-card')
  await card.getByLabel('Wide (mm)').fill('5')
  await card.getByRole('button', { name: 'Drill' }).click()
  await expect(card).toHaveCount(0, { timeout: 30_000 })

  await combine.getByRole('button', { name: 'Take it apart' }).click()
  await expect(parts.getByRole('listitem')).toHaveCount(2, { timeout: 30_000 })
  await page.getByRole('button', { name: 'Undo' }).click()
  await expect(parts.getByRole('listitem')).toHaveCount(1, { timeout: 30_000 })
  await parts.getByRole('button', { name: 'Block' }).click()
  await expect(edges).toContainText('Upright edges: rounded, 6 mm', { timeout: 30_000 })
  await page.waitForTimeout(1500)
  await page.screenshot({ path: 'test-results/edges-again.png' })
})

test('a person puts 3D parts together without any agent', async ({ page }) => {
  test.setTimeout(120_000)
  await page.goto(BASE)
  await page.getByLabel('Project name').fill('Shelf bracket')
  await page.getByRole('button', { name: 'Create project' }).click()
  await openTab(page, '3D model')
  await page.getByLabel('Largest size').fill('150')
  await page.screenshot({ path: 'test-results/by-hand-start.png' })
  await page.getByRole('button', { name: 'Start by hand' }).click()
  await page.getByRole('button', { name: 'Add a part…' }).click()
  const form = page.getByRole('form', { name: 'Add a part' })
  await form.getByLabel('Name', { exact: true }).fill('Wall plate')
  await form.getByLabel('Length').fill('80')
  await form.getByLabel('Width').fill('40')
  await form.getByLabel('Height').fill('6')
  await form.getByRole('button', { name: 'Add it' }).click()
  const parts = page.getByRole('list', { name: 'Parts' })
  await expect(parts.getByRole('button', { name: 'Wall plate' })).toBeVisible({ timeout: 30_000 })

  // Drill a hole where the user clicks.
  await page.waitForTimeout(500)
  await page.getByRole('button', { name: 'Point and ask' }).click()
  const box = (await page.locator('[data-testid=cad-scene] canvas').boundingBox())!
  await page.mouse.click(box.x + box.width / 2, box.y + box.height / 2)
  const card = page.getByTestId('spot-card')
  await expect(card).toContainText('flat face', { ignoreCase: true })
  await card.getByLabel('Wide (mm)').fill('12')
  await page.screenshot({ path: 'test-results/by-hand-drill.png' })
  await card.getByRole('button', { name: 'Drill' }).click()
  await expect(card).toHaveCount(0, { timeout: 30_000 })

  // A second part lands beside it, and is moved and turned.
  await page.getByRole('button', { name: 'Add a part…' }).click()
  await form.getByLabel('Shape').selectOption('shaft')
  await form.getByRole('button', { name: 'Add it' }).click()
  await expect(parts.getByRole('listitem')).toHaveCount(2, { timeout: 30_000 })
  const place = page.getByRole('form', { name: 'Place' })
  await place.getByLabel('Z (mm)').fill('25')
  await place.getByLabel('Z (mm)').press('Enter')
  await expect(place.getByLabel('Z (mm)')).toHaveValue('25')
  await place.getByLabel('Z (mm)').press('ArrowUp')
  await expect(place.getByLabel('Z (mm)')).toHaveValue('26')
  await place.getByRole('button', { name: 'Y', exact: true }).click()
  await place.getByRole('button', { name: 'Another one' }).click()
  await expect(parts.getByRole('listitem')).toHaveCount(3)
  await page.waitForTimeout(500)
  await page.screenshot({ path: 'test-results/by-hand.png' })
  await place.getByRole('button', { name: 'Remove' }).click()
  await expect(parts.getByRole('listitem')).toHaveCount(2)
  // A lid on the plate, held by a screw with one click.
  await parts.getByRole('button', { name: 'Shaft or rod' }).first().click()
  await place.getByRole('button', { name: 'Remove' }).click()
  await page.getByRole('button', { name: 'Add a part…' }).click()
  await form.getByLabel('Name', { exact: true }).fill('Block')
  for (const [label, value] of [['Length', '40'], ['Width', '40'], ['Height', '20']] as const) await form.getByLabel(label).fill(value)
  await form.getByRole('button', { name: 'Add it' }).click()
  await expect(parts.getByRole('listitem')).toHaveCount(2, { timeout: 30_000 })
  await place.getByLabel('X (mm)').fill('0')
  await place.getByLabel('Z (mm)').fill('-20')
  await place.getByLabel('Z (mm)').press('Enter')
  await expect(place.getByLabel('Z (mm)')).toHaveValue('-20')
  await page.getByRole('button', { name: 'Fit' }).click()
  await page.waitForTimeout(800)
  await page.getByRole('button', { name: 'Point and ask' }).click()
  await page.mouse.click(box.x + box.width / 2 - 60, box.y + box.height / 2 + 23)
  await expect(card).toContainText('flat face', { ignoreCase: true })
  await page.screenshot({ path: 'test-results/by-hand-screw.png' })
  await card.getByRole('button', { name: 'Screw it on' }).click()
  await expect(parts.getByRole('button', { name: /M3 x \d+ mm screw/ })).toBeVisible({ timeout: 45_000 })
  await page.screenshot({ path: 'test-results/by-hand-screwed.png' })
  // Step by step back, to before the shaft was removed. The plate keeps its first hole.
  const back = page.getByRole('button', { name: 'Undo' })
  await expect(back).toHaveAttribute('title', /Put in a screw/)
  await back.click()
  await expect(parts.getByRole('listitem')).toHaveCount(2, { timeout: 30_000 })
  for (let n = 0; n < 4 && !/Remove/.test((await back.getAttribute('title')) ?? ''); n++) {
    const now = await back.getAttribute('title')
    await expect(back).toBeEnabled()
    await back.click()
    await expect(back).not.toHaveAttribute('title', now!)
  }
  await expect(parts.getByRole('listitem')).toHaveCount(1)
  await expect(back).toBeEnabled()
  await page.locator('body').press('Control+z')
  await expect(parts.getByRole('button', { name: 'Shaft or rod' })).toBeVisible()
  await page.getByRole('button', { name: 'Redo' }).click()
  await expect(parts.getByRole('listitem')).toHaveCount(1)
  await expect(back).toBeEnabled()
  await back.click()
  await expect(parts.getByRole('button', { name: 'Shaft or rod' })).toBeVisible()
  await expect(page.getByRole('alert')).toHaveCount(0)
  await page.screenshot({ path: 'test-results/by-hand-undo.png' })
  // It is a real project: the print tab knows the parts.
  await openTab(page, 'Print')
  await expect(page.getByRole('region', { name: 'Parts to print' })).toContainText('Wall plate', { timeout: 30_000 })
})

test('a ready-made circuit becomes the design without an agent', async ({ page }) => {
  await page.goto(BASE)
  await page.getByRole('region', { name: 'Examples' }).getByRole('button', { name: /Lamp with a knob/ }).click()
  await page.getByRole('button', { name: 'Go on without an agent' }).click()
  await page.getByRole('button', { name: 'Use as the design' }).click()
  await expect(page.getByText('Your draft is now the design.')).toBeVisible({ timeout: 20_000 })
  await expect(page.getByRole('button', { name: 'Download files' })).toBeEnabled()
})

test.describe('live code', () => {
  test.skip(!HAS_ARDUINO, 'arduino-cli isn’t installed')
  /** What the page gets from the server: the last value of a channel. */
  const follow = (page: Page) => {
    let channels: string[] = []
    let last: number[] = []
    page.on('response', async (r) => {
      if (/firmware_live_start$/.test(r.url())) channels = ((await r.json().catch(() => null)) as { channels: string[] } | null)?.channels ?? []
      if (!/firmware_live_step$/.test(r.url())) return
      const bytes = Buffer.from(((await r.json().catch(() => null)) as { samples: string } | null)?.samples ?? '', 'base64')
      const rows = new Float32Array(bytes.buffer.slice(bytes.byteOffset, bytes.byteOffset + bytes.length))
      if (rows.length) last = [...rows.slice(-channels.length)]
    })
    return (channel: string) => last[channels.indexOf(channel)] ?? 0
  }

  test('code runs live in the circuit, and a button changes what it does', async ({ page }) => {
    const amps = follow(page)
    await page.goto(BASE)
    await page.getByRole('region', { name: 'Examples' }).getByRole('button', { name: /Traffic light/ }).click()
    await page.getByRole('button', { name: 'Live with code' }).click()
    const panel = page.getByRole('region', { name: 'Running code' })
    await expect(panel).toContainText('The code of U1 is running')
    // The pins belong to the code now, and only the button is left to press.
    await expect(page.getByText('D11 (PIN11)')).toHaveCount(0)
    await expect.poll(() => amps('I(D3)'), { timeout: 20_000 }).toBeGreaterThan(0.005)
    await page.screenshot({ path: 'test-results/live-code.png' })
    await page.getByRole('switch', { name: /^SW1/ }).click()
    await expect.poll(() => amps('I(D2)'), { timeout: 5000 }).toBeGreaterThan(0.005) // yellow, long before its time
    await page.getByRole('switch', { name: /^SW1/ }).click()
    await expect.poll(() => amps('I(D1)'), { timeout: 8000 }).toBeGreaterThan(0.005)
    await page.getByRole('button', { name: 'Stop live' }).click()
    await expect(panel).toHaveCount(0)
    await expect(page.getByTestId('bench')).toBeVisible()
  })

  test('a whole machine opens, ready to run', async ({ page }) => {
    await page.goto(BASE)
    await page.getByRole('region', { name: 'Examples' }).getByRole('button', { name: /Sliding gate/ }).click()
    const machine = page.getByTestId('machine')
    await expect(machine).toBeVisible({ timeout: 40_000 })
    await page.getByRole('button', { name: 'Start' }).click()
    await expect(page.getByTestId('live-serial')).toContainText('ready', { timeout: 40_000 })
    await page.getByRole('switch', { name: /SW1/ }).click()
    await expect(page.getByTestId('live-serial')).toContainText('opening', { timeout: 40_000 })
    // Opened again later, it still shows the machine rather than an empty list of recordings.
    await page.reload()
    await openTab(page, 'Motion sim')
    await expect(machine).toBeVisible()
  })

  /** Opens a whole machine and starts it. Returns the position of a joint, in mm or degrees. */
  const drive = async (page: Page, name: RegExp) => {
    await page.goto(BASE)
    await page.getByRole('region', { name: 'Examples' }).getByRole('button', { name }).click()
    await expect(page.getByTestId('machine')).toBeVisible({ timeout: 60_000 })
    await page.getByRole('button', { name: 'Start' }).click()
    await expect(page.getByTestId('live-serial')).toContainText('ready', { timeout: 40_000 })
    return async (joint: string) => parseFloat((await page.getByTestId(`joint-${joint}`).locator('.font-read').textContent()) ?? '')
  }

  test('a robot arm remembers where it was', async ({ page }) => {
    test.setTimeout(170_000)
    const at = await drive(page, /Robot arm/)
    await page.getByRole('slider', { name: 'RV1 Position' }).fill('0.7')
    await page.getByRole('slider', { name: 'RV2 Position' }).fill('0.8')
    await expect.poll(() => at('turn'), { timeout: 40_000 }).toBeGreaterThan(29)
    await expect.poll(() => at('shoulder'), { timeout: 40_000 }).toBeGreaterThan(42)
    await page.setViewportSize({ width: 1600, height: 950 })
    await page.screenshot({ path: 'test-results/example-arm.png' })
    const serial = page.getByTestId('live-serial')
    const press = async (name: RegExp, says: string) => {
      await page.getByRole('switch', { name }).click()
      await expect(serial).toContainText(says, { timeout: 30_000 })
      await page.getByRole('switch', { name }).click()
    }
    await press(/SW1/, 'position 1 remembered')
    await page.getByRole('slider', { name: 'RV1 Position' }).fill('0.4')
    await page.getByRole('slider', { name: 'RV4 Position' }).fill('0')
    await expect.poll(() => at('turn'), { timeout: 40_000 }).toBeLessThan(-13)
    await press(/SW1/, 'position 2 remembered')
    await press(/SW2/, 'playing')
    await expect.poll(() => at('turn'), { timeout: 40_000 }).toBeGreaterThan(27)
    await page.setViewportSize({ width: 1366, height: 768 })
    await page.screenshot({ path: 'test-results/example-arm-small.png' })
    await expect(serial).toContainText('done', { timeout: 40_000 })
    expect(await at('turn')).toBeLessThan(-12)
  })

  test('a joystick turns a camera, and its button centres it', async ({ page }) => {
    test.setTimeout(150_000)
    const at = await drive(page, /Camera head/)
    await page.getByRole('slider', { name: 'U2 Left and right' }).fill('1')
    await page.getByRole('slider', { name: 'U2 Up and down' }).fill('1')
    await expect.poll(() => at('pan'), { timeout: 20_000 }).toBeLessThan(-20)
    await page.screenshot({ path: 'test-results/example-camera-moves.png' })
    await expect.poll(() => at('pan'), { timeout: 20_000 }).toBeLessThan(-52)
    await expect.poll(() => at('tilt'), { timeout: 20_000 }).toBeGreaterThan(37)
    await page.screenshot({ path: 'test-results/example-camera.png' })
    await page.getByRole('switch', { name: 'U2 Button' }).click()
    await expect.poll(async () => Math.abs(await at('pan')), { timeout: 20_000 }).toBeLessThan(3)
    await expect(page.getByRole('region', { name: 'Problems' })).toHaveCount(0)
  })

  test('a barrier opens for a car that is pushed, and closes behind it', async ({ page }) => {
    test.setTimeout(150_000)
    const at = await drive(page, /Garage with a barrier/)
    const car = page.getByRole('slider', { name: 'Push Car by hand' })
    await expect(page.getByTestId('light-D1')).toContainText('On')
    await car.fill('230') // below the arm
    await expect.poll(() => at('arm'), { timeout: 20_000 }).toBeGreaterThan(25)
    await page.screenshot({ path: 'test-results/example-barrier-moves.png' })
    await expect.poll(() => at('arm'), { timeout: 20_000 }).toBeGreaterThan(85)
    await expect.poll(() => at('car'), { timeout: 20_000 }).toBeGreaterThan(229)
    await expect(page.getByTestId('light-D2')).toContainText('On')
    await expect(page.getByTestId('light-D1')).toContainText('Off')
    await expect(page.getByTestId('link-U2')).toContainText('measures how far car is from 380 mm')
    await expect(car).toHaveValue(/^2(29|30)/) // the slider shows where the car really is
    await page.screenshot({ path: 'test-results/example-barrier.png' })
    await car.fill('340')
    await expect(page.getByTestId('live-serial')).toContainText('close', { timeout: 30_000 })
    await expect.poll(() => at('arm'), { timeout: 20_000 }).toBeLessThan(5)
    await expect(page.getByRole('region', { name: 'Problems' })).toHaveCount(0)
  })

  /** Starts an example live. Returns the panel of the running code. */
  const go = async (page: Page, name: RegExp) => {
    await page.goto(BASE)
    await page.getByRole('region', { name: 'Examples' }).getByRole('button', { name }).click()
    await page.getByRole('button', { name: 'Live with code' }).click()
    const panel = page.getByRole('region', { name: 'Running code' })
    await expect(panel).toContainText('The code of U1 is running')
    return panel
  }

  test('a parking sensor beeps faster and shows its tone', async ({ page }) => {
    const amps = follow(page)
    const panel = await go(page, /Parking sensor/)
    const tone = panel.getByTestId('tone-BZ1')
    await expect(tone).toHaveAttribute('data-hertz', /^(99\d|100\d)$/, { timeout: 20_000 })
    await expect(panel.getByTestId('serial-graph')).toBeVisible()
    expect(await panel.evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1) // nothing is cut off
    await page.screenshot({ path: 'test-results/live-parking.png' })
    await expect(panel.getByRole('button', { name: 'Sound on' })).toBeVisible() // silent until somebody wants it
    const distance = page.getByRole('slider', { name: 'U2 Distance' })
    await distance.fill('10')
    await expect.poll(() => amps('I(D3)'), { timeout: 8000 }).toBeGreaterThan(0.005)
    await expect(tone).toContainText(/1[45]\d\d Hz, F♯6/, { timeout: 8000 })
    await panel.getByRole('button', { name: 'Sound on' }).click()
    await expect(panel.getByRole('button', { name: 'Sound off' })).toBeVisible()
  })

  test('a shift register runs its lights, and a missing library is named with its command', async ({ page }) => {
    const amps = follow(page)
    await go(page, /Running light/)
    await expect.poll(() => amps('I(D7)'), { timeout: 20_000 }).toBeGreaterThan(0.004)
    await expect(page.getByText(/^QA \(QA\)/)).toHaveCount(0) // the chip decides, not a person
    await page.screenshot({ path: 'test-results/live-shift.png' })
    await page.getByRole('button', { name: 'Stop live' }).click()
    await openTab(page, 'Code')
    await page.locator('.cm-content').fill('#include <Servo.h>\n#include <LiquidCrystal_I2C.h>\nvoid setup() {}\nvoid loop() {}\n')
    await expect(page.getByTestId('save-state')).toHaveText('Saved', { timeout: 10_000 })
    await page.getByRole('button', { name: 'Check code' }).click()
    const missing = page.getByTestId('missing-libraries')
    await expect(missing).toContainText('arduino-cli lib install "Servo" "LiquidCrystal I2C"', { timeout: 20_000 })
    await expect(missing).toContainText('Forge doesn’t download anything by itself')
    await page.screenshot({ path: 'test-results/missing-library.png' })
  })

  test('a knob moves a light around a ring, and a button changes its colour', async ({ page }) => {
    const panel = await go(page, /Ring of colours/)
    const ring = panel.getByRole('img', { name: 'DS1, the LED ring' })
    await expect(ring).toHaveAttribute('data-lit', '5', { timeout: 20_000 })
    const middle = () => ring.evaluate((c: HTMLCanvasElement) => [...c.getContext('2d')!.getImageData(c.width / 2, c.height - 31, 1, 1).data.slice(0, 3)])
    expect(Math.max(...(await middle()))).toBeLessThan(60)
    await page.getByRole('slider', { name: 'U2 Clicks clockwise' }).fill('6') // half around
    await expect.poll(async () => Math.max(...(await middle())), { timeout: 8000 }).toBeGreaterThan(240)
    await page.screenshot({ path: 'test-results/live-ring.png' })
    const red = (await middle())[0]!
    await page.getByRole('switch', { name: 'U2 Button' }).click()
    await expect.poll(async () => (await middle())[0], { timeout: 8000 }).toBeLessThan(red - 60) // green now
  })

  test('a thermometer writes letters, and a night light sees the dark', async ({ page }) => {
    const panel = await go(page, /Thermometer with letters/)
    const lcd = panel.getByRole('img', { name: 'DS1, the LCD' })
    await expect(lcd).toHaveAttribute('data-text', '25.0 °C  50 %\nFeels good', { timeout: 20_000 })
    await page.getByRole('slider', { name: 'U2 Temperature' }).fill('-7')
    await expect(lcd).toHaveAttribute('data-text', /^-7\.\d °C {2}50 %/, { timeout: 12_000 })
    await page.screenshot({ path: 'test-results/live-lcd.png' })

    const amps = follow(page)
    await go(page, /Night light/)
    await page.getByRole('switch', { name: /^U2/ }).click()
    await page.getByRole('slider', { name: 'R1 Light' }).fill(String(Math.log(2)))
    await expect.poll(() => amps('I(D1)'), { timeout: 12_000 }).toBeGreaterThan(0.005)
    await page.screenshot({ path: 'test-results/live-night.png' })
  })

  test('a plant calls when its soil is dry', async ({ page }) => {
    const amps = follow(page)
    const panel = await go(page, /Plant that tells you/)
    await expect.poll(() => amps('I(D1)'), { timeout: 20_000 }).toBeGreaterThan(0.005)
    const soil = page.getByRole('slider', { name: 'U2 How wet the soil is' })
    await soil.fill('10')
    await expect(panel).toContainText('I\'m thirsty!', { timeout: 12_000 })
    await expect.poll(() => amps('I(D2)'), { timeout: 8000 }).toBeGreaterThan(0.005)
    await expect(panel.getByTestId('serial-graph')).toContainText('wet', { timeout: 20_000 })
    await page.waitForTimeout(1000) // the lamps are drawn a little later than the data comes
    await page.screenshot({ path: 'test-results/live-plant.png' })
    await soil.fill('80')
    await expect(panel).toContainText('Thank you!', { timeout: 12_000 })
    await expect.poll(() => amps('I(D1)'), { timeout: 8000 }).toBeGreaterThan(0.005)
  })

  test('a display and Serial work live, from the Code tab', async ({ page }) => {
    await page.goto(BASE)
    await page.getByRole('region', { name: 'Examples' }).getByRole('button', { name: /Weather station/ }).click()
    await openTab(page, 'Code')
    await page.getByRole('button', { name: 'Run live' }).click()
    const serial = page.getByTestId('live-serial')
    await expect(serial).toContainText('25.00 C', { timeout: 20_000 })
    await page.getByRole('textbox', { name: 'Text for the code' }).fill('f')
    await page.getByRole('region', { name: 'Running code' }).getByRole('button', { name: 'Send' }).click()
    await expect(serial).toContainText('77.00 F', { timeout: 10_000 })
    await expect.poll(() => page.getByRole('img', { name: /^DS1/ }).getAttribute('data-lit').then(Number)).toBeGreaterThan(50)
    await page.screenshot({ path: 'test-results/live-display.png' })
  })
})

test('a ring of holes: repeat a shape, then cut all of them out', async ({ page }) => {
  test.setTimeout(120_000)
  await page.goto(BASE)
  await page.getByLabel('Project name').fill('Lamp shade')
  await page.getByRole('button', { name: 'Create project' }).click()
  await openTab(page, '3D model')
  await page.getByRole('button', { name: 'Start by hand' }).click()
  const parts = page.getByRole('list', { name: 'Parts' })
  for (const [shape, name, sizes] of [['cylinder', 'Disc', { Diameter: '90', Height: '6' }], ['box', 'Slot', { Length: '20', Width: '6', Height: '30' }]] as const) {
    await page.getByRole('button', { name: 'Add a part…' }).click()
    const form = page.getByRole('form', { name: 'Add a part' })
    await form.getByLabel('Shape').selectOption(shape)
    await form.getByLabel('Name', { exact: true }).fill(name)
    for (const [label, value] of Object.entries(sizes)) await form.getByLabel(label).fill(value)
    await form.getByRole('button', { name: 'Add it' }).click()
    await expect(parts.getByRole('button', { name })).toBeVisible({ timeout: 30_000 })
  }
  const place = page.getByRole('form', { name: 'Place' })
  for (const [axis, value] of [['X', '28'], ['Y', '0'], ['Z', '-10']] as const) {
    await place.getByLabel(`${axis} (mm)`).fill(value)
    await place.getByLabel(`${axis} (mm)`).press('Enter')
    await page.waitForTimeout(400)
  }
  await place.getByRole('button', { name: 'Repeat…' }).click()
  const repeat = page.getByRole('form', { name: 'Repeat' })
  await repeat.getByLabel('In a circle').check()
  await repeat.getByLabel('How many').fill('10')
  await page.screenshot({ path: 'test-results/repeat-form.png' })
  await repeat.getByRole('button', { name: 'Place them' }).click()
  await expect(parts.getByRole('button', { name: 'Slot' })).toHaveCount(10)
  await page.waitForTimeout(800)
  await page.screenshot({ path: 'test-results/repeat-ring.png' })
  await parts.getByRole('button', { name: 'Disc' }).click()
  const combine = page.getByRole('region', { name: 'Combine' })
  await combine.getByLabel('With').selectOption({ index: 1 })
  await expect(combine.getByLabel('Also with the other 9 like it')).toBeChecked()
  await combine.getByRole('button', { name: /^Cut/ }).click()
  await expect(parts.getByRole('button', { name: 'Slot' })).toHaveCount(0, { timeout: 30_000 })
  await expect(combine).toContainText('one shape and 10 of another')
  await page.waitForTimeout(800)
  await page.screenshot({ path: 'test-results/repeat-cut.png' })
  // Back to the disc and the one slot, step by step.
  await page.getByRole('button', { name: 'Undo' }).click()
  await expect(parts.getByRole('button', { name: 'Slot' })).toHaveCount(10, { timeout: 30_000 })
  await page.getByRole('button', { name: 'Undo' }).click()
  await expect(parts.getByRole('button', { name: 'Slot' })).toHaveCount(1, { timeout: 30_000 })
  await page.getByRole('button', { name: 'Redo' }).click()
  await page.getByRole('button', { name: 'Redo' }).click()
  await expect(parts.getByRole('button', { name: 'Slot' })).toHaveCount(0, { timeout: 30_000 })
})
