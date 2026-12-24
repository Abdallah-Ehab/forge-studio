import { Vector3 } from 'three'
import { expect, it } from 'vitest'
import { along, axisNow, base, besideMove, carriers, corners, gearOf, jointId, jointOf, sliders, through, travel } from '@/lib/joints'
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

it('follows a train of gears in both directions', () => {
  const gear = (id: string, driver: string, driven: string, ratio: number) => ({ id, kind: 'gear', driver_joint_id: driver, driven_joint_id: driven, ratio }) as unknown as Joint
  const train = { ...a, joints: [gear('x', 'one', 'two', -2), gear('y', 'two', 'three', -4)] }
  expect(Object.fromEntries(along(train, 'one'))).toEqual({ two: -0.5, three: 0.125 })
  expect(Object.fromEntries(along(train, 'three'))).toEqual({ two: -4, one: 8 })
})

it('knows a gear, also with something joined to it', () => {
  const gear = { id: 'g', generator: 'spur_gear', parameters: { teeth: 20, module: { value: 0.2, unit: 'cm' } } } as unknown as Part
  const joined = { id: 'j', combined: { first: 'g' } } as unknown as Part
  expect(gearOf(joined, { g: gear, j: joined })).toEqual({ teeth: 20, module: 2 })
  expect(gearOf({ id: 'b', generator: 'box' } as Part, {})).toBeNull()
})

it('puts a part against another one', () => {
  const lid = { low: [110, -20, 0], high: [150, 20, 3] }
  const box = { low: [-50, -35, 0], high: [50, 35, 25] }
  const after = (where: Parameters<typeof besideMove>[2], gap?: number) => {
    const by = besideMove(lid, box, where, gap)
    return [lid.low.map((v, i) => v + by[i]!), lid.high.map((v, i) => v + by[i]!)]
  }
  expect(after('on top')).toEqual([[-20, -20, 25], [20, 20, 28]])
  expect(after('below', 0.5)).toEqual([[-20, -20, -3.5], [20, 20, -0.5]])
  expect(after('on the left')).toEqual([[-90, -20, 11], [-50, 20, 14]])
  expect(after('behind', 2)).toEqual([[-20, 37, 11], [20, 77, 14]])
  expect(after('in the middle', 9)).toEqual([[-20, -20, 11], [20, 20, 14]])
})

it('gives joints that move together one slider, and no one leaves its limits', () => {
  const joint = (id: string, kind: string, limits?: [number, number], more = {}) => ({ id, kind, parent: null, child: id, limits: limits ? { lower: { value: limits[0], unit: kind === 'prismatic' ? 'mm' : 'deg' }, upper: { value: limits[1], unit: kind === 'prismatic' ? 'mm' : 'deg' } } : null, ...more })
  const of = (...joints: object[]) => sliders({ instances: [], joints } as unknown as typeof a).map((s) => [s.joint.id, Math.round(s.low), Math.round(s.high)])
  const screw = { driver_joint_id: 'screw', driven_joint_id: 'nut', lead: { value: 8, unit: 'mm' } }
  expect(of(joint('screw', 'revolute'), joint('nut', 'prismatic', [0, 200]), joint('c', 'screw', undefined, screw))).toEqual([['nut', 0, 200]])
  const gear = (ratio: number) => joint('c', 'gear', undefined, { driver_joint_id: 'crank', driven_joint_id: 'lid', ratio })
  expect(of(joint('crank', 'revolute'), joint('lid', 'revolute', [0, 100]), gear(0.5))).toEqual([['lid', 0, 100]])
  // The lid does two degrees for one of the crank, so the crank may only do 50 of its 80.
  expect(of(joint('crank', 'revolute', [-20, 80]), joint('lid', 'revolute', [0, 100]), gear(0.5))).toEqual([['crank', 0, 50]])
  expect(of(joint('crank', 'revolute'), joint('lid', 'revolute'), gear(-2))).toEqual([['crank', -180, 180]])
})
