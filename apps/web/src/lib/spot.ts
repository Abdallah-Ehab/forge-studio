import { Mesh, Vector3, type Camera, type Intersection, type Object3D, type Plane } from 'three'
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
export function firstVisible(hits: Intersection[], clip: Plane | null): { instanceId: string; point: Vector3; group: Object3D; hit: Intersection } | null {
  for (const h of hits) {
    if (clip && clip.distanceToPoint(h.point) < 0) continue
    for (let o: Object3D | null = h.object; o; o = o.parent) {
      if (o.userData.instance_id) return { instanceId: o.userData.instance_id as string, point: h.point, group: o, hit: h }
    }
  }
  return null
}

/** The corner of the clicked face that is next to the click on the screen, if there is one. In world coordinates. */
export function cornerNear(hit: Intersection, camera: Camera, size: { width: number; height: number }, clip: Plane | null, within = 12): Vector3 | null {
  if (!hit.face || !(hit.object instanceof Mesh)) return null
  const screen = (p: Vector3) => { const v = p.clone().project(camera); return [(v.x * size.width) / 2, (v.y * size.height) / 2] as const }
  const at = screen(hit.point)
  let best: Vector3 | null = null
  let least = within
  for (const n of [hit.face.a, hit.face.b, hit.face.c]) {
    const p = hit.object.localToWorld(new Vector3().fromBufferAttribute(hit.object.geometry.getAttribute('position'), n))
    if (clip && clip.distanceToPoint(p) < 0) continue
    const s = screen(p)
    const far = Math.hypot(s[0] - at[0], s[1] - at[1])
    if (far <= least) { least = far; best = p }
  }
  return best
}

/** How far two places are apart, in mm and in Forge's own directions with z up. */
export function apart(a: Vector3, b: Vector3): { far: number; along: [number, number, number] } {
  const d = b.clone().sub(a).multiplyScalar(1000)
  return { far: d.length(), along: [Math.abs(d.x), Math.abs(d.z), Math.abs(d.y)] }
}
