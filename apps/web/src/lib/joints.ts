// Joints as a person sets them: on which part, through which place, how far. Numbers are in mm and degrees, z up.
import { Box3, Matrix4, Vector3 } from 'three'
import type { Assembly, Joint, Part, PartInstance, Quantity } from '@/types/forge'
import { partBox, transformMatrix } from './kinematics'
import { toBase } from './units'

export type Way = 'revolute' | 'prismatic' | 'fixed'
export type AxisName = 'x' | 'y' | 'z'
export const AXIS: Record<AxisName, [number, number, number]> = { x: [1, 0, 0], y: [0, 1, 0], z: [0, 0, 1] }
const isWay = (kind: Joint['kind']): kind is Way => kind === 'revolute' || kind === 'prismatic' || kind === 'fixed'

/** The joint that carries this part. It can have only one. */
export const jointOf = (a: Assembly | null, id: string): Joint | undefined => a?.joints.find((j) => j.child === id && isWay(j.kind))

/** What a part can be fastened to: not to itself, nor to anything that it carries. */
export function carriers(a: Assembly, id: string): PartInstance[] {
  const carried = new Set([id])
  for (let before = 0; before !== carried.size;) {
    before = carried.size
    for (const j of a.joints) if (j.child && j.parent && isWay(j.kind) && carried.has(j.parent)) carried.add(j.child)
  }
  return a.instances.filter((i) => !carried.has(i.id))
}

/** The smallest and largest corner of a placed part, or null when its size isn't known. */
export function corners(part: Part | undefined, at: PartInstance): { low: number[]; high: number[] } | null {
  const box = partBox(part)?.applyMatrix4(transformMatrix(at.transform))
  if (!box) return null
  const mm = (v: number) => Math.round(v * 1e6) / 1000
  return { low: [mm(box.min.x), mm(-box.max.z), mm(box.min.y)], high: [mm(box.max.x), mm(-box.min.z), mm(box.max.y)] }
}

/** The two directions across an axis: to the right, and up, as somebody sees them who looks along it. */
export const across = (axis: AxisName): [number, number] => ({ x: [1, 2], y: [0, 2], z: [0, 1] })[axis] as [number, number]

/** A place of the axis in a part: `right` and `up` go from 0 to 1. */
export function through(c: { low: number[]; high: number[] }, axis: AxisName, right: number, up: number): number[] {
  const out = c.low.map((v, i) => (v + c.high[i]!) / 2)
  const [r, u] = across(axis)
  out[r] = c.low[r]! + (c.high[r]! - c.low[r]!) * right
  out[u] = c.low[u]! + (c.high[u]! - c.low[u]!) * up
  return out.map((v) => Math.round(v * 1000) / 1000)
}

export const WHERE = { 'on top': [2, 1], below: [2, -1], 'on the right': [0, 1], 'on the left': [0, -1], behind: [1, 1], 'in front': [1, -1], 'in the middle': [0, 0] } as const
export type Where = keyof typeof WHERE

/** How far a part has to move to touch another one on this side, in the middle of it. In mm. */
export function besideMove(part: { low: number[]; high: number[] }, other: { low: number[]; high: number[] }, where: Where, gap = 0): number[] {
  const [axis, side] = WHERE[where]
  return [0, 1, 2].map((i) => {
    const to = side && i === axis
      ? (side > 0 ? other.high[i]! - part.low[i]! + gap : other.low[i]! - part.high[i]! - gap)
      : (other.low[i]! + other.high[i]! - part.low[i]! - part.high[i]!) / 2
    return Math.round(to * 1000) / 1000 + 0
  })
}

const PER = { revolute: 180 / Math.PI, prismatic: 1000, fixed: 1 }
/** From degrees or mm to what the poses are made of, radians or metres. */
export const base = (kind: Way, value: number): number => value / PER[kind]

/** How far it can go, in degrees or mm. Without limits a turning part goes all the way round; for a sliding one nobody knows. */
export function travel(j: Joint): [number, number] {
  const kind = j.kind as Way
  if (j.limits) return [toBase(j.limits.lower) * PER[kind], toBase(j.limits.upper) * PER[kind]].map((v) => Math.round(v * 1000) / 1000) as [number, number]
  return kind === 'revolute' ? [-180, 180] : [-50, 50]
}

/** The axis of the part's joint as it lies now, when what carries the part has moved too. In the coordinates of the scene. */
export function axisNow(a: Assembly, origin: Vector3, axis: Vector3, parent: string | null, poses: Map<string, Matrix4>): { at: Vector3; way: Vector3 } {
  const home = a.instances.find((i) => i.id === parent)
  const now = parent ? poses.get(parent) : undefined
  if (!home || !now) return { at: origin, way: axis }
  const moved = now.clone().multiply(transformMatrix(home.transform).invert())
  return { at: origin.clone().applyMatrix4(moved), way: axis.clone().transformDirection(moved) }
}

/** The ends of a line along the axis that sticks out of the part on both sides. */
export function axisLine(at: Vector3, way: Vector3, box: Box3 | null): [Vector3, Vector3] {
  const size = box ? box.getSize(new Vector3()).length() : 0.05
  const middle = box ? at.clone().addScaledVector(way, box.getCenter(new Vector3()).sub(at).dot(way)) : at
  return [middle.clone().addScaledVector(way, -size * 0.75), middle.clone().addScaledVector(way, size * 0.75)]
}

/** An id for the new joint that nothing has yet. */
export function jointId(a: Assembly, child: string): string {
  const taken = new Set(a.joints.map((j) => j.id))
  let id = `${child}-joint`
  for (let n = 2; taken.has(id); n++) id = `${child}-joint-${n}`
  return id
}

/** The joints that turn along with this one through gears, belts and screws, and how much each one does for one unit of it. */
export function along(a: Assembly, id: string): Map<string, number> {
  const out = new Map([[id, 1]])
  for (let before = 0; before !== out.size;) {
    before = out.size
    for (const c of a.joints) {
      if (!c.driver_joint_id || !c.driven_joint_id) continue
      const k = c.kind === 'screw' ? (c.lead ? toBase(c.lead) / (2 * Math.PI) : 0) : c.ratio ? 1 / c.ratio : 0
      if (!k) continue
      const [from, to] = [out.get(c.driver_joint_id), out.get(c.driven_joint_id)]
      if (from !== undefined && to === undefined) out.set(c.driven_joint_id, from * k)
      else if (to !== undefined && from === undefined) out.set(c.driver_joint_id, to / k)
    }
  }
  out.delete(id)
  return out
}

/** One slider for each group of joints that move together, with a way that none of them has to leave. */
export function sliders(a: Assembly): { joint: Joint; low: number; high: number }[] {
  const done = new Set<string>()
  const out: { joint: Joint; low: number; high: number }[] = []
  for (const first of a.joints) {
    if ((first.kind !== 'revolute' && first.kind !== 'prismatic') || done.has(first.id)) continue
    const group = [first, ...[...along(a, first.id).keys()].map((id) => a.joints.find((j) => j.id === id)).filter((j) => j !== undefined)]
    for (const j of group) done.add(j.id)
    const joint = group.find((j) => j.limits) ?? first
    let [low, high] = travel(joint)
    for (const [id, times] of along(a, joint.id)) {
      const other = group.find((j) => j.id === id)
      if (!other?.limits || !times) continue
      const ends = travel(other).map((v) => (base(other.kind as Way, v) / times) * PER[joint.kind as Way]).sort((x, y) => x - y)
      low = Math.max(low, ends[0]!)
      high = Math.min(high, ends[1]!)
    }
    if (high > low) out.push({ joint, low, high })
  }
  return out
}

/** The spur gear that a part is, also when other shapes were joined to it or cut out of it. */
export function gearOf(part: Part | undefined, parts: Record<string, Part>): { teeth: number; module: number } | null {
  for (let n = 0; part?.combined && n < 50; n++) part = parts[part.combined.first]
  if (part?.generator !== 'spur_gear') return null
  const { teeth, module } = part.parameters
  const mm = typeof module === 'object' && module && 'unit' in module ? toBase(module as Quantity) * 1000 : Number(module)
  return Number(teeth) > 0 && mm > 0 ? { teeth: Number(teeth), module: mm } : null
}
