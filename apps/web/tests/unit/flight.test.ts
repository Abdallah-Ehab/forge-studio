import { Vector3 } from 'three'
import { expect, it } from 'vitest'
import type { Control } from '@/lib/bench'
import { atRest, flownTo, stands, sticksOf, valueAt } from '@/lib/flight'
import { driven, moves, Odometer, speedAt } from '@/lib/floor'
import { RunFrames } from '@/lib/frames'

const names = ['x', 'y', 'z', 'qw', 'qx', 'qy', 'qz'].map((k) => `flight(${k})`)
function run(rows: number[][], dt = 0.1): RunFrames {
  const r = new RunFrames('r', 'cosim', names, 0, dt)
  const bytes = new Uint8Array(new Float32Array(rows.flat()).buffer)
  r.append({ run_id: 'r', kind: 'cosim', t0: 0, dt, channels: names, frames: btoa(String.fromCharCode(...bytes)) })
  return r
}

it('puts a machine in the air where the scene has y up', () => {
  const half = Math.SQRT1_2
  const p = flownTo(run([[1, 2, 3, half, 0, 0, half]]), 0)! // a quarter turn to the left
  expect([p.x, p.y, p.up]).toEqual([1, 2, 3])
  expect(p.turned).toBeCloseTo(Math.PI / 2, 5)
  expect(p.leans).toBeCloseTo(0, 3)
  // Its nose, which was at +x, now looks along +y, which is -z in the scene.
  const nose = new Vector3(1, 0, 0).applyMatrix4(p.matrix)
  expect(nose.distanceTo(new Vector3(1, 3, -3))).toBeLessThan(1e-5)
  const over = flownTo(run([[0, 0, 1, Math.cos(0.25), 0, Math.sin(0.25), 0]]), 0)! // nose down
  expect(over.leans).toBeCloseTo(0.5, 5)
  expect(new Vector3(1, 0, 0).applyMatrix4(over.matrix).y).toBeLessThan(1)
})

it('measures speed and way in the air too', () => {
  const r = run([0, 1, 2, 3].map((n) => [0.03 * n, 0, 0.04 * n, 1, 0, 0, 0]))
  expect(moves(r)).toBe(true)
  expect(driven(r, 0.1)!.up).toBeCloseTo(0.04)
  expect(speedAt(r, 0.3)).toBeCloseTo(0.5, 4)
  expect(new Odometer(r).until(0.35)).toBeCloseTo(0.15, 4)
  expect(flownTo(new RunFrames('n', 'cosim', ['q(a)'], 0, 0.1), 0)).toBeNull()
})

it('finds a remote control and turns places into values', () => {
  const c = (id: string, value: number, minimum: number): Control => ({ id, ref: id.split('.')[0]!, label: '', kind: 'slider', value, minimum, maximum: 100, unit: 'percent', names: null, reading: true })
  const all = [c('U4.roll', 0, -100), c('U4.pitch', 50, -100), c('U4.throttle', 50, 0), c('U4.yaw', 0, -100), c('U4.switch_a', 0, 0), c('U3.distance', 20, 2)]
  const [s, ...more] = sticksOf(all)
  expect(more).toEqual([])
  expect(s!.ref).toBe('U4')
  expect(s!.knob).toBeNull()
  expect(stands(s!.roll, s!.pitch)).toEqual([0.5, 0.75])
  expect([valueAt(s!.roll, 0), valueAt(s!.roll, 0.5), valueAt(s!.throttle, 2)]).toEqual([-100, 0, 100])
  expect(sticksOf(all.slice(1))).toEqual([])
  expect(atRest([s!])).toEqual([['U4.throttle', 0], ['U4.pitch', 0]]) // the others are there already
})
