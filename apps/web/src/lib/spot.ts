import { Vector3, type Intersection, type Object3D, type Plane } from 'three'
import type { QuantityVec3, Spot } from '@/types/forge'

/** Where the user points, before or after it is sent. `point` is in metres in the frame of the 3D file. */
export interface Pointer { partId: string; instanceId: string | null; point: Vector3 }

/** The 3D files are in metres with y up, and Forge's own coordinates have z up. */
export const toPart = (p: Vector3): QuantityVec3 => ({ value: [p.x * 1000, -p.z * 1000, p.y * 1000], unit: 'mm' })
export const fromSpot = (s: Spot): Pointer => {
  const k = { mm: 1e-3, cm: 1e-2, m: 1 }[s.point.unit] ?? 1e-3
  const [x, y, z] = s.point.value as [number, number, number]
  return { partId: s.part_id, instanceId: s.instance_id, point: new Vector3(x * k, z * k, -y * k) }
}

/** The first thing under the mouse that isn't cut away, and the placed part it belongs to. */
export function firstVisible(hits: Intersection[], clip: Plane | null): { instanceId: string; point: Vector3; group: Object3D } | null {
  for (const h of hits) {
    if (clip && clip.distanceToPoint(h.point) < 0) continue
    for (let o: Object3D | null = h.object; o; o = o.parent) {
      if (o.userData.instance_id) return { instanceId: o.userData.instance_id as string, point: h.point, group: o }
    }
  }
  return null
}
