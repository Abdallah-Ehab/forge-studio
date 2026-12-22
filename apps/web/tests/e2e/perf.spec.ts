// The largest sizes to support: 300 circuit elements and 200 parts, both playing.
//
// Uses the machine's GPU when headless Chromium can get at one. The frame rate still depends on the GPU and on what else
// is running, so it is printed with the renderer's name, not asserted. What is asserted is the page's own CPU time per
// frame (script, style and layout), which has to fit in the 16.7 ms that 60 fps allows.
import type { Page } from '@playwright/test'
import { expect, openCircuit, openTab, test } from './helpers'

const BUDGET_MS = 1000 / 60

async function measure(page: Page, seconds = 4): Promise<{ fps: number; work: number; all: number }> {
  const cdp = await page.context().newCDPSession(page)
  // CPU time rather than wall time, so that other work on the machine doesn't count.
  await cdp.send('Performance.enable', { timeDomain: 'threadTicks' })
  const busy = async () => {
    const { metrics } = await cdp.send('Performance.getMetrics')
    const of = (n: string) => metrics.find((m) => m.name === n)!.value
    return { work: of('ScriptDuration') + of('RecalcStyleDuration') + of('LayoutDuration'), all: of('TaskDuration') }
  }
  const before = await busy()
  const { frames, ms } = await page.evaluate((s) => new Promise<{ frames: number; ms: number }>((done) => {
    const start = performance.now()
    let frames = 0
    const tick = () => {
      frames++
      const ms = performance.now() - start
      if (ms < s * 1000) requestAnimationFrame(tick)
      else done({ frames, ms })
    }
    requestAnimationFrame(tick)
  }), seconds)
  const after = await busy()
  return { fps: (frames * 1000) / ms, work: ((after.work - before.work) * 1000) / frames, all: ((after.all - before.all) * 1000) / frames }
}

async function report(page: Page, what: string): Promise<void> {
  await page.waitForTimeout(2500) // loading isn't part of playback
  const { fps, work, all } = await measure(page)
  const gpu = await page.evaluate(() => {
    const gl = document.createElement('canvas').getContext('webgl2')
    const info = gl?.getExtension('WEBGL_debug_renderer_info')
    return gl && info ? String(gl.getParameter(info.UNMASKED_RENDERER_WEBGL)) : 'no WebGL'
  })
  const text = `${what}: ${work.toFixed(1)} ms CPU per frame for script, style and layout (${all.toFixed(1)} ms with painting); ${fps.toFixed(0)} fps on ${gpu}`
  test.info().annotations.push({ type: 'performance', description: text })
  console.log(text)
  expect(work).toBeLessThan(BUDGET_MS)
}

test('300 circuit elements animate within a 60 fps frame', async ({ page }) => {
  await page.goto('/?mock=1&stress=1')
  await openCircuit(page, 'Recordings')
  await expect(page.locator('[data-ref]')).toHaveCount(300, { timeout: 30_000 })
  await expect(page.getByRole('button', { name: 'Pause' })).toBeVisible()
  await report(page, '300 circuit elements')
})

test('200 moving parts animate within a 60 fps frame', async ({ page }) => {
  await page.goto('/?mock=1&stress=1')
  await openTab(page, 'Motion sim')
  await expect(page.getByTestId('motion-pane')).toBeVisible({ timeout: 30_000 })
  await expect(page.getByRole('button', { name: 'Pause' })).toBeVisible()
  await report(page, '200 moving parts')
})
