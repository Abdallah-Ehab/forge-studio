import { expect, it } from 'vitest'
import { encodeFrames, RunFrames } from '@/lib/frames'
import { shownFrom } from '@/lib/markers'
import type { SimMarker } from '@/types/forge'

/** Frames every 0.1 s, with a limit of 70 and the given needed torques. */
function run(need: number[]): RunFrames {
  const channels = ['tau_req(m)', 'tau_avail(m)']
  const r = new RunFrames('r', 'mujoco', channels, 0, 0.1)
  r.append({ run_id: 'r', kind: 'mujoco', t0: 0, dt: 0.1, channels, frames: encodeFrames(new Float32Array(need.flatMap((v) => [v, 70]))) } as Parameters<RunFrames['append']>[0])
  return r
}
const stall: SimMarker = { t: { value: 0.1, unit: 's' }, kind: 'stall', message: 'm stalls', ref: 'm' }

it('shows a stall once the needed torque is over the limit, in either direction', () => {
  expect(shownFrom(stall, run([0, 63.5, 68, 75, 95]))).toBeCloseTo(0.3)
  expect(shownFrom(stall, run([0, -63.5, -75, -95, -95]))).toBeCloseTo(0.2)
})
it('uses the marked time when it is already over, never goes over, or has no torque data', () => {
  expect(shownFrom(stall, run([0, 88, 88]))).toBe(0.1)
  expect(shownFrom(stall, run([0, 60, 60]))).toBe(0.1)
  expect(shownFrom({ ...stall, ref: 'other' }, run([0, 60, 90]))).toBe(0.1)
  expect(shownFrom({ ...stall, kind: 'collision' }, run([0, 60, 90]))).toBe(0.1)
})
