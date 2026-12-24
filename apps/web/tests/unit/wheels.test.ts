import { expect, it } from 'vitest'
import { drives, forwards, mountOf, standOf } from '@/lib/wheels'
import type { Assembly, Part, Transform } from '@/types/forge'

const part = (x: number, y: number, z: number) => ({ bounding_box: { min: { value: [-x / 2, -y / 2, -z / 2], unit: 'mm' }, max: { value: [x / 2, y / 2, z / 2], unit: 'mm' } } }) as unknown as Part
const parts = { plate: part(160, 80, 10), wheel: part(60, 8, 60), arm: part(60, 8, 20), ball: part(20, 20, 20) }
const at = (x: number, y: number, z: number, rotation = [1, 0, 0, 0]) => ({ translation: { value: [x, y, z], unit: 'mm' }, rotation }) as Transform
const joint = (id: string, child: string, axis: number[], origin: number[], more = {}) => ({ id, kind: 'revolute', parent: 'plate', child, axis, origin: { value: origin, unit: 'mm' }, limits: null, ...more })
const car = {
  instances: [
    { id: 'plate', part_id: 'plate', transform: at(0, 0, 40) }, { id: 'left', part_id: 'wheel', transform: at(0, 60, 30) },
    { id: 'right', part_id: 'wheel', transform: at(0, -60, 30) }, { id: 'ball', part_id: 'ball', transform: at(-70, 0, 10) },
    { id: 'arm', part_id: 'arm', transform: at(50, 0, 60) }, { id: 'radar', part_id: 'ball', transform: at(0, 0, 60) },
  ],
  joints: [
    joint('left_wheel', 'left', [0, 1, 0], [0, 60, 30]), joint('right_wheel', 'right', [0, -1, 0], [0, -60, 30]), joint('lift', 'arm', [0, 1, 0], [50, 0, 60]), joint('look', 'radar', [0, 0, 1], [0, 0, 60]),
  ],
} as unknown as Assembly

it('finds the wheels and what else stands on the floor', () => {
  const s = standOf(car, parts)
  expect(s.wheels).toEqual([
    { joint: 'left_wheel', part: 'left', likely: true }, { joint: 'right_wheel', part: 'right', likely: true }, { joint: 'lift', part: 'arm', likely: false },
  ])
  expect(s.rests).toEqual([{ part: 'ball', likely: true }])
  expect(drives(s)).toBe(true)
  expect(drives(standOf({ ...car, joints: car.joints.slice(2) }, parts))).toBe(false)
  expect(forwards(car, ['left_wheel'])).toEqual([1, 0, 0])
})

it('finds them however far a wheel is turned about its axle, and with a tyre that is a part of its own', () => {
  const about = (degrees: number) => [Math.cos((degrees * Math.PI) / 360), 0, Math.sin((degrees * Math.PI) / 360), 0]
  const straight = standOf(car, parts)
  for (const [l, r] of [[30, 45], [45, 45], [20, 0], [90, -10]] as const) {
    const instances = car.instances.map((i) => (i.id === 'left' ? { ...i, transform: at(0, 60, 30, about(l)) } : i.id === 'right' ? { ...i, transform: at(0, -60, 30, about(r)) } : i))
    expect(standOf({ ...car, instances }, parts)).toEqual(straight)
  }
  const hub = { ...parts, wheel: part(40, 8, 40), tyre: part(60, 8, 60) }
  const dressed = {
    instances: [...car.instances, { id: 'tyre_l', part_id: 'tyre', transform: at(0, 60, 30, about(45)) }, { id: 'tyre_r', part_id: 'tyre', transform: at(0, -60, 30) }],
    joints: [...car.joints, { id: 'a', kind: 'fixed', parent: 'left', child: 'tyre_l' }, { id: 'b', kind: 'fixed', parent: 'right', child: 'tyre_r' }],
  } as unknown as Assembly
  expect(standOf(dressed, hub)).toEqual(straight)
})

it('looks out of the side of a part, however the part is turned', () => {
  expect(mountOf(parts.plate, at(0, 0, 0), [1, 0, 0])).toEqual({ point: { value: [80, 0, 0], unit: 'mm' }, direction: [1, 0, 0] })
  // Turned by 90 degrees to the left, its own -y side looks forwards.
  expect(mountOf(parts.plate, at(0, 0, 0, [Math.SQRT1_2, 0, 0, Math.SQRT1_2]), [1, 0, 0])).toEqual({ point: { value: [0, -40, 0], unit: 'mm' }, direction: [0, -1, 0] })
  expect(mountOf(parts.ball, at(0, 0, 0), [0, 0, -1])!.point.value).toEqual([0, 0, -10])
})
