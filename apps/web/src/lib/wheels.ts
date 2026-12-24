// Which joints of a machine are probably its wheels, what else stands on the floor, and where a sensor on it looks from.
import { Box3, Quaternion, Vector3 } from 'three'
import type { Assembly, Part, QuantityVec3, Transform } from '@/types/forge'
import { partBox, toScene, transformMatrix } from './kinematics'
import { toBase } from './units'

export interface Stand {
  /** Turning joints that a wheel could sit on, with the part that turns. `likely`: it is round and reaches the lowest place. */
  wheels: { joint: string; part: string; likely: boolean }[]
  /** Other parts, lowest first. `likely`: it stands as low as the wheels, such as a ball caster. */
  rests: { part: string; likely: boolean }[]
}
const FLAT = Math.sin((15 * Math.PI) / 180) // how far the axle may point up
const ROUND = 0.12
const LOOSE = 0.003 // m
const NEAR = 0.02

export function standOf(a: Assembly, parts: Record<string, Part>): Stand {
  const box = new Map<string, Box3>()
  for (const i of a.instances) { const b = partBox(parts[i.part_id]); if (b) box.set(i.id, b.applyMatrix4(transformMatrix(i.transform))) }
  const lowest = Math.min(...[...box.values()].map((b) => b.min.y))
  const wheels = a.joints.flatMap((j) => {
    const b = j.child ? box.get(j.child) : undefined
    const axis = toScene(j.axis).normalize()
    if (j.kind !== 'revolute' || !j.child || !b || Math.abs(axis.y) > FLAT) return []
    const size = b.getSize(new Vector3())
    // Seen along the axle, a wheel is as high as it is long.
    const along = Math.abs(axis.x) > Math.abs(axis.z) ? size.z : size.x
    const round = Math.abs(size.y / along - 1) < ROUND
    return [{ joint: j.id, part: j.child, likely: round && !j.limits && b.min.y - lowest < LOOSE }]
  })
  const turning = new Set(wheels.map((w) => w.part))
  const rests = [...box].filter(([id, b]) => !turning.has(id) && b.min.y - lowest < NEAR).sort((x, y) => x[1].min.y - y[1].min.y)
    .map(([part, b]) => ({ part, likely: b.min.y - lowest < LOOSE }))
  return { wheels, rests }
}

/** With two likely wheels, it is worth asking whether this is a machine that drives. */
export const drives = (s: Stand): boolean => s.wheels.filter((w) => w.likely).length > 1

/** Forwards for this machine: across its axles, and flat. */
export function forwards(a: Assembly, joints: string[]): [number, number, number] {
  const axis = a.joints.find((j) => joints.includes(j.id))?.axis
  return axis && Math.abs(axis[0]) > Math.abs(axis[1]) ? [0, 1, 0] : [1, 0, 0]
}

/** Where a sensor looks from, in the frame of its own part: out of the side of the part that faces `way`, a direction in the assembly. */
export function mountOf(part: Part, t: Transform, way: readonly [number, number, number]): { point: QuantityVec3; direction: [number, number, number] } | null {
  const b = part.bounding_box
  if (!b) return null
  const [w, x, y, z] = t.rotation
  const d = new Vector3(...way).normalize().applyQuaternion(new Quaternion(x, y, z, w).normalize().invert())
  const mm = (q: QuantityVec3) => q.value.map((value) => toBase({ value, unit: q.unit }) * 1000) as [number, number, number]
  const all = new Box3(new Vector3(...mm(b.min)), new Vector3(...mm(b.max)))
  const [at, half] = [all.getCenter(new Vector3()), all.getSize(new Vector3()).multiplyScalar(0.5)]
  const far = Math.min(...([['x'], ['y'], ['z']] as ['x' | 'y' | 'z'][]).map(([k]) => (Math.abs(d[k]) > 1e-6 ? half[k] / Math.abs(d[k]) : Infinity)))
  at.addScaledVector(d, far)
  const tidy = (v: number, by: number) => Math.round(v * by) / by + 0
  return { point: { value: [tidy(at.x, 100), tidy(at.y, 100), tidy(at.z, 100)], unit: 'mm' }, direction: [tidy(d.x, 1e6), tidy(d.y, 1e6), tidy(d.z, 1e6)] }
}
