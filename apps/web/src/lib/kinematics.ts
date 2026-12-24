// Assembly poses. Forge data is Z-up; the scene is Y-up in metres: (x, y, z) -> (x, z, -y).
import { Box3, Matrix4, Quaternion, Vector3 } from 'three'
import type { Assembly, Joint, Part, QuantityVec3, Transform } from '@/types/forge'
import type { RunFrames } from './frames'
import { toBase } from './units'

export const toScene = (v: readonly number[]): Vector3 => new Vector3(v[0], v[2], -v[1]!)
export const metres = (q: QuantityVec3): Vector3 => toScene(q.value.map((v) => toBase({ value: v, unit: q.unit })))

export function transformMatrix(t: Transform): Matrix4 {
  const [w, x, y, z] = t.rotation
  return new Matrix4().compose(metres(t.translation), new Quaternion(x, z, -y, w), new Vector3(1, 1, 1))
}

export function partBox(part: Part | undefined): Box3 | null {
  const b = part?.bounding_box
  return b ? new Box3().setFromPoints([metres(b.min), metres(b.max)]) : null
}

const COUPLINGS = new Set(['gear', 'belt', 'screw'])

/** Joint positions at time t (rad or m), filling in geared joints the run doesn't report. */
export function jointPositions(a: Assembly, run: RunFrames, t: number): Map<string, number> {
  const q = new Map<string, number>()
  for (const j of a.joints) {
    const v = run.value(`q(${j.id})`, t)
    if (Number.isFinite(v)) q.set(j.id, v)
  }
  return coupled(a, q)
}

/** Adds the positions of geared, belted and screw-driven joints that follow from the given ones. */
export function coupled(a: Assembly, q: Map<string, number>): Map<string, number> {
  // Again until nothing new follows, because a train can be listed in any order.
  for (let more = true; more;) {
    more = false
    for (const c of a.joints) {
      if (!COUPLINGS.has(c.kind) || !c.driver_joint_id || !c.driven_joint_id) continue
      // Travel of the driven joint per unit of driver travel.
      const k = c.kind === 'screw' ? (c.lead ? toBase(c.lead) / (2 * Math.PI) : 0) : c.ratio ? 1 / c.ratio : 0
      if (!k) continue
      const driver = q.get(c.driver_joint_id)
      const driven = q.get(c.driven_joint_id)
      if (driver !== undefined && driven === undefined) { q.set(c.driven_joint_id, driver * k); more = true }
      else if (driven !== undefined && driver === undefined) { q.set(c.driver_joint_id, driven / k); more = true }
    }
  }
  return q
}

/** Forward kinematics. Joint origins and axes are in the assembly frame at the home pose. */
export class Kinematics {
  readonly home = new Map<string, Matrix4>()
  private readonly jointOf = new Map<string, { joint: Joint; origin: Vector3; axis: Vector3 }>()

  constructor(readonly assembly: Assembly) {
    for (const i of assembly.instances) this.home.set(i.id, transformMatrix(i.transform))
    for (const joint of assembly.joints) {
      if (joint.child && !COUPLINGS.has(joint.kind)) {
        this.jointOf.set(joint.child, { joint, origin: metres(joint.origin), axis: toScene(joint.axis).normalize() })
      }
    }
  }

  /** World matrix per instance. */
  pose(q: Map<string, number>): Map<string, Matrix4> {
    const moved = new Map<string, Matrix4>()
    const delta = (id: string, depth: number): Matrix4 => {
      const known = moved.get(id)
      if (known) return known
      const j = this.jointOf.get(id)
      // The depth limit stops a loop of joints from hanging the page.
      const base = j?.joint.parent && depth < 200 ? delta(j.joint.parent, depth + 1).clone() : new Matrix4()
      const v = j ? (q.get(j.joint.id) ?? 0) : 0
      if (j && v !== 0) {
        if (j.joint.kind === 'revolute') {
          base.multiply(new Matrix4().makeTranslation(j.origin)).multiply(new Matrix4().makeRotationAxis(j.axis, v))
            .multiply(new Matrix4().makeTranslation(j.origin.clone().negate()))
        } else if (j.joint.kind === 'prismatic') base.multiply(new Matrix4().makeTranslation(j.axis.clone().multiplyScalar(v)))
      }
      moved.set(id, base)
      return base
    }
    return new Map([...this.home].map(([id, h]) => [id, delta(id, 0).clone().multiply(h)]))
  }
}

export function assemblyBounds(a: Assembly, parts: Record<string, Part>): Box3 {
  const all = new Box3()
  for (const i of a.instances) {
    const b = partBox(parts[i.part_id])
    if (b) all.union(b.applyMatrix4(transformMatrix(i.transform)))
  }
  return all
}

/** How far each instance moves apart in the exploded view, at full spread. */
export function explodeOffsets(a: Assembly, parts: Record<string, Part>): Map<string, Vector3> {
  const bounds = assemblyBounds(a, parts)
  const out = new Map<string, Vector3>()
  if (bounds.isEmpty()) return out
  const mid = bounds.getCenter(new Vector3())
  const size = bounds.getSize(new Vector3()).length()
  a.instances.forEach((i, n) => {
    const b = partBox(parts[i.part_id])
    const c = b ? b.applyMatrix4(transformMatrix(i.transform)).getCenter(new Vector3()) : mid.clone()
    const d = c.sub(mid)
    // Parts that share a centre still separate, because each is also lifted by its place in the build order.
    out.set(i.id, d.multiplyScalar(1.5).add(new Vector3(0, (n / a.instances.length - 0.5) * size * 0.45, 0)))
  })
  return out
}

/** The order to put instances together: what carries others comes first, then what hangs on it. */
export function assemblyOrder(a: Assembly): string[] {
  const children = new Map<string, string[]>()
  const carried = new Set<string>()
  for (const j of a.joints) {
    if (COUPLINGS.has(j.kind) || !j.child || !j.parent) continue
    children.set(j.parent, [...(children.get(j.parent) ?? []), j.child])
    carried.add(j.child)
  }
  const ids = a.instances.map((i) => i.id)
  const out = new Set<string>()
  // Whatever a loop of joints keeps out of reach comes last.
  for (const start of [...ids.filter((id) => !carried.has(id)), ...ids]) {
    const queue = [start]
    for (let id = queue.shift(); id !== undefined; id = queue.shift()) {
      if (out.has(id)) continue
      out.add(id)
      queue.push(...(children.get(id) ?? []))
    }
  }
  return ids.length === out.size ? [...out] : [...out].filter((id) => ids.includes(id))
}

/** Where each instance is fastened: at its joint, or else at its middle. */
export function fasteningPoints(a: Assembly, parts: Record<string, Part>): Map<string, Vector3> {
  const out = new Map<string, Vector3>()
  for (const i of a.instances) {
    const box = partBox(parts[i.part_id])
    if (box) out.set(i.id, box.applyMatrix4(transformMatrix(i.transform)).getCenter(new Vector3()))
  }
  for (const j of a.joints) if (j.child && !COUPLINGS.has(j.kind)) out.set(j.child, metres(j.origin))
  return out
}
