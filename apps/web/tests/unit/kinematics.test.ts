import { Vector3 } from 'three'
import { expect, it } from 'vitest'
import { RunFrames } from '@/lib/frames'
import { coupled, explodeOffsets, jointPositions, Kinematics, metres, toScene } from '@/lib/kinematics'
import { mockAssembly, mockPart } from '@/mocks/parts'
import { simulateMotion } from '@/mocks/sims'

const a = mockAssembly(true)
const kin = new Kinematics(a)
const at = (id: string, q: Record<string, number>, p = new Vector3()) => p.clone().applyMatrix4(kin.pose(new Map(Object.entries(q))).get(id)!)
const near = (v: Vector3, x: number, y: number, z: number) => { expect(v.x).toBeCloseTo(x, 6); expect(v.y).toBeCloseTo(y, 6); expect(v.z).toBeCloseTo(z, 6) }

it('converts Z-up millimetres to Y-up metres', () => {
  near(toScene([1, 2, 3]), 1, 3, -2)
  near(metres({ value: [10, 20, 30], unit: 'mm' }), 0.01, 0.03, -0.02)
})

it('is the assembled pose at zero', () => {
  near(at('camera', {}), 0, 0.094, 0)
})

it('turns the camera left on positive pan and up on positive tilt', () => {
  const lens = new Vector3(0.05, 0, 0) // 50 mm ahead, along assembly +X
  near(at('camera', { pan: Math.PI / 2 }, lens), 0, 0.094, -0.05) // assembly +Y
  near(at('camera', { tilt: Math.PI / 4 }, lens), 0.05 * Math.SQRT1_2, 0.094 + 0.05 * Math.SQRT1_2, 0)
  near(at('camera', { pan: Math.PI / 2, tilt: Math.PI / 2 }, lens), 0, 0.144, 0)
  near(at('base', { pan: 1, tilt: 1 }), 0, 0, 0)
})

it('works out a geared joint the run does not report', () => {
  const { batches } = simulateMotion('m', 3)
  const full = new RunFrames('m', 'mujoco', batches[0]!.channels, 0, batches[0]!.dt)
  batches.forEach((b) => full.append(b))
  const q = jointPositions(a, full, 1.2)
  full.index.delete('q(tilt_pinion)')
  expect(jointPositions(a, full, 1.2).get('tilt_pinion')).toBeCloseTo(q.get('tilt_pinion')!, 5)
  expect(q.get('tilt_pinion')).toBeCloseTo(-3 * q.get('tilt')!, 5)
})

it('separates every part in the exploded view', () => {
  const parts = Object.fromEntries(a.instances.map((i) => [i.part_id, mockPart(i.part_id)]))
  const list = [...explodeOffsets(a, parts).values()]
  expect(list).toHaveLength(a.instances.length)
  list.forEach((x, i) => list.slice(i + 1).forEach((y) => expect(x.distanceTo(y)).toBeGreaterThan(0.005)))
})

it('turns a whole train of gears, in whatever order it is listed', () => {
  const gear = (driver: string, driven: string) => ({ id: driver + driven, kind: 'gear', driver_joint_id: driver, driven_joint_id: driven, ratio: -2 })
  const train = { ...a, joints: [gear('a', 'b'), gear('b', 'c'), gear('c', 'd')] } as unknown as typeof a
  expect(Object.fromEntries(coupled(train, new Map([['d', 1]])))).toEqual({ d: 1, c: -2, b: 4, a: -8 })
})
