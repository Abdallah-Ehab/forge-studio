import { Box3, Vector3 } from 'three'
import { expect, it } from 'vitest'
import { snugDistance } from '@/components/Scene3D'
import { driven, floorBounds, linesOf, Odometer, onFloor, placed, placesAt, speedAt, wallsOf, type Floor } from '@/lib/floor'
import { encodeFrames, RunFrames } from '@/lib/frames'
import { Kinematics } from '@/lib/kinematics'
import { mockAssembly } from '@/mocks/parts'

const mm = (value: number) => ({ value, unit: 'mm' })
const deg = (value: number) => ({ value, unit: 'deg' })
const floor: Floor = {
  wheels: [], rests: [], grip: 0.6, slide: 0.2,
  start: { x: mm(100), y: mm(200), turned: deg(90) }, room: { width: mm(2000), depth: mm(1000) }, boxes: [],
  walls: [{ id: 'fence', path: { value: [[0, 0], [0, 300]], unit: 'mm' }, height: mm(80) }],
  lines: [{ path: { value: [[0, 0], [100, 0], [100, 100]], unit: 'mm' }, width: mm(18), smooth: false, closed: false }],
}
/** Rows of x, y and turn, 0.1 s apart. */
function drive(rows: number[][]): RunFrames {
  const channels = ['floor(x)', 'floor(y)', 'floor(turn)']
  const run = new RunFrames('r', 'cosim', channels, 0, 0.1)
  run.append({ run_id: 'r', kind: 'cosim', t0: 0, dt: 0.1, channels, frames: encodeFrames(new Float32Array(rows.flat())) })
  return run
}
const near = (v: Vector3, x: number, y: number, z: number) => { expect(v.x).toBeCloseTo(x, 5); expect(v.y).toBeCloseTo(y, 5); expect(v.z).toBeCloseTo(z, 5) }

it('knows where a recording moved the boxes', () => {
  const box = { id: 'crate', x: mm(300), y: mm(-50), width: mm(100), depth: mm(100), height: mm(100), turned: deg(0) }
  const out = { floor: { ...floor, boxes: [box] }, works: true, wheels: [], outline: [], level: mm(0), controls: [] }
  expect(placesAt(out, 9)).toEqual({}) // a recording from before moves were kept
  const moved = { ...out, moves: [{ at: 0.5, id: 'crate', axis: 'x' as const, to: 0.45 }, { at: 1, id: 'crate', axis: 'y' as const, to: 0.1 }, { at: 1, id: 'gone', axis: 'x' as const, to: 1 }] }
  expect([0, 0.5, 2].map((t) => placesAt(moved, t))).toEqual([{}, { crate: [0.45, -0.05] }, { crate: [0.45, 0.1] }])
})

it('turns the machine from x towards y, which is into the scene', () => {
  // 50 mm in front of a machine that looks along y is 50 mm further along y.
  near(new Vector3(0.05, 0.03, 0).applyMatrix4(onFloor(0.1, 0.2, Math.PI / 2)), 0.1, 0.03, -0.25)
})

it('moves every part with the machine, and leaves the assembly alone', () => {
  const a = mockAssembly(true)
  const kin = new Kinematics(a)
  const id = a.instances[0]!.id
  const before = kin.home.get(id)!.clone()
  const run = drive([[0, 0, 0], [1, 2, 0]])
  const there = new Vector3().setFromMatrixPosition(placed(kin, a, run, 0.1).get(id)!)
  const home = new Vector3().setFromMatrixPosition(before)
  near(there, home.x + 1, home.y, home.z - 2)
  expect(kin.home.get(id)!.equals(before)).toBe(true)
  expect(driven(new RunFrames('x', 'cosim', ['q(a)'], 0, 0.1), 0)).toBeNull()
})

it('makes walls and lines from their paths', () => {
  const walls = wallsOf(floor)
  expect(walls).toHaveLength(5) // one, and the four of the room
  expect(walls[0]).toMatchObject({ x: 0, y: 0.15, high: 0.08 })
  expect(walls[0]!.wide).toBeCloseTo(0.31)
  expect(walls[0]!.turned).toBeCloseTo(Math.PI / 2)
  expect(linesOf(floor)).toHaveLength(2)
  const size = floorBounds(floor, 0, new Box3(new Vector3(-0.1, 0, -0.1), new Vector3(0.1, 0.1, 0.1))).getSize(new Vector3())
  near(size, 2.02, 0.15, 1.02)
})

it('counts the way that was driven, not the jump back to the start', () => {
  const meter = new Odometer(drive([[0, 0, 0], [0.006, 0, 0], [0.006, 0.008, 0], [0.1, 0, 0], [0.11, 0, 0]]))
  expect(meter.until(0.2)).toBeCloseTo(0.014, 5)
  expect(meter.until(0.4)).toBeCloseTo(0.024, 5)
  const run = drive([[0, 0, 0], [0.006, 0, 0], [0.5, 0, 0]])
  expect([speedAt(run, 0), speedAt(run, 0.1), speedAt(run, 0.2)].map((v) => +v.toFixed(4))).toEqual([0, 0.06, 0])
  expect(meter.until(0.1)).toBeCloseTo(0.006, 5) // the clock was turned back
})

it('comes as near to a room as its corners allow', () => {
  // Seen from the front, 2 m wide and 1 m high, its front is 0.5 m before its middle. At 90 degrees, half as wide as far.
  const room = new Box3(new Vector3(-1, -0.5, -0.5), new Vector3(1, 0.5, 0.5))
  expect(snugDistance(room, new Vector3(0, 0, 1), 90, 1)).toBeCloseTo(1.5)
  expect(snugDistance(room, new Vector3(0, 0, 1), 90, 2)).toBeCloseTo(1)
})
