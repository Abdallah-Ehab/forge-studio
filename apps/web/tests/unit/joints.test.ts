import { Vector3 } from 'three'
import { expect, it } from 'vitest'
import { axisNow, base, carriers, corners, jointId, jointOf, through, travel } from '@/lib/joints'
import { Kinematics, metres, toScene } from '@/lib/kinematics'
import { mockAssembly } from '@/mocks/parts'
import type { Joint, Part, PartInstance } from '@/types/forge'

const a = mockAssembly(true)
const tilt = a.joints.find((j) => j.id === 'tilt')!

it('offers only what the part does not carry itself', () => {
  const carried = jointOf(a, tilt.child!)
  expect(carried?.id).toBe('tilt')
  expect(carriers(a, tilt.parent!).map((i) => i.id)).not.toContain(tilt.child)
  expect(carriers(a, tilt.child!).map((i) => i.id)).toContain(tilt.parent)
  expect(jointId(a, 'tilt')).toBe('tilt-joint')
})

it('finds the corners with z up, and a place of the axis', () => {
  const box = { min: { value: [-10, -5, 0], unit: 'mm' }, max: { value: [10, 5, 8], unit: 'mm' } }
  const at = { id: 'lid', part_id: 'lid', transform: { translation: { value: [100, 20, 30], unit: 'mm' }, rotation: [1, 0, 0, 0] } } as PartInstance
  const c = corners({ bounding_box: box } as unknown as Part, at)!
  expect(c).toEqual({ low: [90, 15, 30], high: [110, 25, 38] })
  expect(through(c, 'x', 1, 0)).toEqual([100, 25, 30]) // along x: y to the right, z up
  expect(through(c, 'z', 0, 0.5)).toEqual([90, 20, 34])
})

it('reads limits in any unit', () => {
  const j = (kind: string, limits: object | null) => ({ kind, limits }) as unknown as Joint
  expect(travel(j('revolute', { lower: { value: 0, unit: 'rad' }, upper: { value: Math.PI / 2, unit: 'rad' } }))).toEqual([0, 90])
  expect(travel(j('prismatic', { lower: { value: -1, unit: 'cm' }, upper: { value: 5, unit: 'mm' } }))).toEqual([-10, 5])
  expect(travel(j('revolute', null))).toEqual([-180, 180])
  expect(base('revolute', 180)).toBeCloseTo(Math.PI)
  expect(base('prismatic', 5)).toBeCloseTo(0.005)
})

it('moves the axis along with what carries the part', () => {
  const poses = new Kinematics(a).pose(new Map([['pan', Math.PI / 2]]))
  const now = axisNow(a, metres(tilt.origin), toScene(tilt.axis), tilt.parent, poses)
  const before = toScene(tilt.axis).normalize()
  expect(now.way.dot(before)).toBeCloseTo(0) // a quarter turn around the upright axis
  expect(now.way.dot(before.clone().applyAxisAngle(new Vector3(0, 1, 0), Math.PI / 2))).toBeCloseTo(1)
})
