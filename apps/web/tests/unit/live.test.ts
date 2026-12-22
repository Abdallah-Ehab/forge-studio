import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { encodeFrames, RunFrames } from '@/lib/frames'
import { LiveRun, toArgs } from '@/lib/live'
import { Playback } from '@/state/playback'
import type { BenchRun, ControlValue } from '@/lib/bench'

/** A capacitor behind a switch, with time constant `tau`. Calculated exactly, the way the server answers. */
function server(tau: number, delay: number, log: { length: number; moments: number }[]) {
  return async (args: ReturnType<typeof toArgs> & { start: { value: number } }): Promise<BenchRun> => {
    const [start, length] = [args.start.value, args.length.value]
    log.push({ length, moments: args.moments.length })
    args.moments.reduce((last, m) => { expect(m.at.value).toBeGreaterThan(last); return m.at.value }, 0)
    expect(length).toBeGreaterThan(args.moments.at(-1)?.at.value ?? 0)
    for (const m of args.moments) for (const c of m.changes) draft = c.value as boolean
    const first = args.before[0]?.value ?? draft
    const at = (t: number) => {
      let [v, goal, now] = [first ? 5 : 0, first ? 5 : 0, 0]
      for (const m of args.moments) {
        if (m.at.value > t) break
        v = goal + (v - goal) * Math.exp(-(m.at.value - now) / tau)
        goal = m.changes[0]!.value ? 5 : 0
        now = m.at.value
      }
      return goal + (v - goal) * Math.exp(-(t - now) / tau)
    }
    const dt = (length - start) / 599
    const frames = encodeFrames(Float32Array.from({ length: 600 }, (_, i) => at(start + i * dt)))
    await new Promise((r) => setTimeout(r, delay))
    return { frames: [{ run_id: 'bench', kind: 'spice_tran', t0: 0, dt, channels: ['V(C)'], frames }] } as unknown as BenchRun
  }
}
let draft = false

beforeEach(() => { vi.useFakeTimers(); draft = false })
afterEach(() => { vi.useRealTimers() })

/** Watches for `ms`, 20 ms at a time. */
async function watch(p: Playback, ms: number) {
  for (let i = 0; i < ms / 20; i++) { await vi.advanceTimersByTimeAsync(20); p.advance(0.02) }
}
function begin(tau: number, delay = 200) {
  const p = new Playback()
  const log: { length: number; moments: number }[] = []
  const onEnd = vi.fn()
  const run: LiveRun = new LiveRun({
    controls: new Map<string, ControlValue>([['S', false]]), pwm: false, play: server(tau, delay, log), clock: () => p.t, onEnd,
    onResult: (_, __, frames) => { p.live = run.rate; p.setRun(frames) },
  })
  return { p, run, log, onEnd, value: () => run.frames!.value('V(C)', p.t) }
}

it('keeps time going and shows a switch when it is pressed', async () => {
  const { p, run, value } = begin(0.3)
  await watch(p, 1000)
  expect(p.t).toBeGreaterThan(0.7)
  expect(value()).toBeCloseTo(0)
  const pressed = p.t
  run.change('S', true)
  await watch(p, 700)
  const since = p.t - pressed
  expect(since).toBeGreaterThan(0.4) // it waited for the answer, and then went on
  expect(value()).toBeCloseTo(5 * (1 - Math.exp(-since / 0.3)), 1)
  run.stop()
})

it('goes on from a half full capacitor, and keeps a short press short', async () => {
  const { p, run, value } = begin(1)
  await watch(p, 1000)
  const at = p.t
  run.change('S', true)
  await vi.advanceTimersByTimeAsync(100) // released before the first answer
  run.change('S', false)
  await watch(p, 1500)
  const top = 5 * (1 - Math.exp(-0.1))
  expect(value()).toBeCloseTo(top * Math.exp(-(p.t - at - 0.1)), 1)
  const done = run.stop()
  expect(done.moments).toHaveLength(2)
  expect(done.moments[1]!.at - done.moments[0]!.at).toBeCloseTo(0.1, 2)
  expect(done.before).toEqual([{ control: 'S', value: false }])
  expect(run.frames!.duration).toBeLessThanOrEqual(p.t + 0.01)
})

it('starts fresh once the circuit is steady, and works when operated right after that', async () => {
  const { p, run, log, value } = begin(0.05)
  await watch(p, 500)
  run.change('S', true)
  await watch(p, 12_000)
  expect(log.at(-1)!.length).toBeLessThan(4)
  expect(log.at(-1)!.moments).toBe(0)
  for (const [i, on] of [false, true, false].entries()) {
    run.change('S', on)
    await watch(p, 700 + i * 130)
    expect(value()).toBeCloseTo(on ? 5 : 0, 1)
  }
  run.stop()
})

it('does not jump to the end of a very slow change', async () => {
  const { p, run, value } = begin(200)
  await watch(p, 500)
  const at = p.t
  run.change('S', true)
  await watch(p, 10_000)
  expect(value()).toBeCloseTo(5 * (1 - Math.exp(-(p.t - at) / 200)), 1)
  run.stop()
})

it('waits when the simulator is slow, and ends at its limit', async () => {
  const slow = begin(0.05, 3000)
  await watch(slow.p, 9000)
  expect(slow.p.t).toBeLessThan(5)
  slow.run.stop()
  const long = begin(0.05, 50)
  await watch(long.p, 62_000)
  expect(long.onEnd).toHaveBeenCalledWith(null)
  expect(long.run.stop().length).toBeCloseTo(60, 0)
})

it('cuts and joins samples of different rates', () => {
  const line = (dt: number, n: number, from: number) => {
    const f = new RunFrames('x', 'spice_tran', ['V(A)'], 0, dt)
    f.append({ run_id: 'x', kind: 'spice_tran', t0: 0, dt, channels: ['V(A)'], frames: encodeFrames(Float32Array.from({ length: n }, (_, i) => from + i * dt)) })
    return f
  }
  const f = line(0.1, 11, 0)
  f.truncate(0.55)
  expect(f.duration).toBeCloseTo(0.5)
  f.extend(line(0.03, 100, 0.55), 0.55, 2)
  expect(f.duration).toBeCloseTo(2)
  for (const t of [0.4, 0.6, 1.3, 2]) expect(f.value('V(A)', t)).toBeCloseTo(t)
})
