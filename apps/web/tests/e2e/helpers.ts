import { expect, test as base, type Page } from '@playwright/test'

/** Every test fails on an uncaught error, a console error, or a request that leaves this machine. */
export const test = base.extend<{ allowErrors: RegExp[]; guard: void }>({
  allowErrors: [[], { option: true }],
  guard: [async ({ page, allowErrors }, use) => {
    const problems: string[] = []
    const add = (text: string) => { if (!allowErrors.some((r) => r.test(text))) problems.push(text) }
    page.on('pageerror', (e) => add(`uncaught: ${e.message}`))
    page.on('console', (m) => { if (m.type() === 'error') add(`console: ${m.text()}`) })
    page.on('request', (r) => { if (!/^(https?|ws):\/\/127\.0\.0\.1[:/]|^(data|blob):/.test(r.url())) add(`external request: ${r.url()}`) })
    await use()
    expect(problems).toEqual([])
  }, { auto: true }],
})
export { expect }

export const lastSeq = async (page: Page): Promise<number> => Number(await page.getByTestId('connection').getAttribute('data-seq'))
export const openTab = (page: Page, name: string) => page.getByRole('tab', { name, exact: true }).click()
/** The circuit itself, or the recorded simulations of it. */
export const openCircuit = async (page: Page, show: 'Build and try' | 'Recordings' = 'Build and try') => {
  await openTab(page, 'Circuit')
  await page.getByRole('radio', { name: show }).click()
}

/** Fraction of pixels in the element that differ from its top-left pixel, to tell a drawn canvas from an empty one. */
export async function painted(page: Page, selector: string): Promise<number> {
  const png = (await page.locator(selector).first().screenshot()).toString('base64')
  return page.evaluate(async (b64) => {
    const img = await createImageBitmap(await (await fetch(`data:image/png;base64,${b64}`)).blob())
    const c = new OffscreenCanvas(img.width, img.height).getContext('2d')!
    c.drawImage(img, 0, 0)
    const d = c.getImageData(0, 0, img.width, img.height).data
    let n = 0
    for (let i = 0; i < d.length; i += 4) if (Math.abs(d[i]! - d[0]!) + Math.abs(d[i + 1]! - d[1]!) + Math.abs(d[i + 2]! - d[2]!) > 40) n++
    return n / (d.length / 4)
  }, png)
}
