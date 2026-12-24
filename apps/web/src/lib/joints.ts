// Joints as a person sets them: on which part, through which place, how far. Numbers are in mm and degrees, z up.
import { Box3, Matrix4, Vector3 } from 'three'
import type { Assembly, Joint, Part, PartInstance } from '@/types/forge'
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
