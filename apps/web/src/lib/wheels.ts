// Which joints of a machine are probably its wheels, what else stands on the floor, and where a sensor on it looks from.
import { Box3, Quaternion, Vector3 } from 'three'
import type { Assembly, Part, QuantityVec3, Transform } from '@/types/forge'
import { metres, partBox, toScene, transformMatrix } from './kinematics'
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

/** The radius of a part around an axle, from its own box: the box around the turned part would grow and shrink with the angle.
 * `round`: both sizes across the axle agree. Null if the part lies askew to the axle. `_round` in driving.py does the same. */
function around(part: Part | undefined, t: Transform, origin: Vector3, axis: Vector3): { radius: number; round: boolean } | null {
  const own = partBox(part)
  if (!own) return null
  const back = transformMatrix(t).invert()
  const at = origin.clone().applyMatrix4(back)
  const way = axis.clone().transformDirection(back)
  const along = (['x', 'y', 'z'] as const).find((k) => Math.abs(way[k]) > 0.9999)
  if (!along) return null
  const size = own.getSize(new Vector3())
  const [a, b] = (['x', 'y', 'z'] as const).filter((k) => k !== along) as ['x' | 'y' | 'z', 'x' | 'y' | 'z']
  const radius = Math.max(...[a, b].flatMap((k) => [Math.abs(own.min[k] - at[k]), Math.abs(own.max[k] - at[k])]))
  return { radius, round: Math.abs(size[a] / size[b] - 1) < ROUND }
}

export function standOf(a: Assembly, parts: Record<string, Part>): Stand {
  const low = new Map<string, number>()
  for (const i of a.instances) { const b = partBox(parts[i.part_id]); if (b) low.set(i.id, b.applyMatrix4(transformMatrix(i.transform)).min.y) }
  const placed = new Map(a.instances.map((i) => [i.id, i]))
  /** A part and what is fixed to it, such as a tyre. */
  const group = (id: string, seen = new Set<string>()): Set<string> => {
    if (!seen.has(id)) { seen.add(id); for (const j of a.joints) if (j.kind === 'fixed' && j.parent === id && j.child) group(j.child, seen) }
    return seen
  }
  const found = a.joints.flatMap((j) => {
    if (j.kind !== 'revolute' || !j.child || !low.has(j.child)) return []
    const axis = toScene(j.axis).normalize()
    if (Math.abs(axis.y) > FLAT) return []
    const origin = metres(j.origin)
    const shapes = [...group(j.child)].flatMap((id) => { const i = placed.get(id); const s = i && around(parts[i.part_id], i.transform, origin, axis); return s ? [{ id, ...s }] : [] })
    const largest = shapes.reduce<(typeof shapes)[number] | null>((m, s) => (!m || s.radius > m.radius ? s : m), null)
    if (largest?.round) for (const s of shapes) low.set(s.id, origin.y - s.radius)
    return [{ j, part: j.child, round: largest?.round ?? false, bottom: largest ? origin.y - largest.radius : low.get(j.child)! }]
  })
  const lowest = Math.min(...low.values())
  const wheels = found.map((f) => ({ joint: f.j.id, part: f.part, likely: f.round && !f.j.limits && f.bottom - lowest < LOOSE }))
  const turning = new Set(found.flatMap((f) => [...group(f.part)]))
  const rests = [...low].filter(([id, y]) => !turning.has(id) && y - lowest < NEAR).sort((x, y) => x[1] - y[1])
    .map(([part, y]) => ({ part, likely: y - lowest < LOOSE }))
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
