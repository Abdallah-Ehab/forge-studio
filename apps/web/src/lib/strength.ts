import { BufferAttribute, BufferGeometry, Color } from 'three'
import type { Pointer } from './spot'
import { toPart } from './spot'

export interface Held { at: Pointer; around: boolean }
export interface Pushed extends Held { amount: string; unit: 'N' | 'kg'; way: Way; /** From how many cm it falls; undefined if it only pushes. */ falls?: string }
export const WAYS = {
  into: 'into the surface', down: 'down (−Z)', up: 'up (+Z)', left: 'left (−X)', right: 'right (+X)', front: 'to the front (−Y)', back: 'to the back (+Y)',
} as const
export type Way = keyof typeof WAYS
const DIRECTION: Record<Exclude<Way, 'into'>, [number, number, number]> = {
  down: [0, 0, -1], up: [0, 0, 1], left: [-1, 0, 0], right: [1, 0, 0], front: [0, -1, 0], back: [0, 1, 0],
}
const G = 9.80665
const AROUND_MM = 8

/** Newtons, or null if it isn't a number above 0. A comma counts as a point. */
export function newtons(p: { amount: string; unit: 'N' | 'kg' }): number | null {
  const v = Number(p.amount.trim().replace(',', '.'))
  return p.amount.trim() && Number.isFinite(v) && v > 0 ? v * (p.unit === 'kg' ? G : 1) : null
}

/** Centimetres from 0 to 1000, or null. */
export function drop(text: string): number | null {
  const v = Number(text.trim().replace(',', '.'))
  return text.trim() && v >= 0 && v <= 1000 ? v : null
}

/** The input of `cad_test_strength`, or null while something is missing. */
export function testInput(partId: string, held: Held[], pushes: Pushed[], safety: number) {
  const place = (h: Held) => ({ point: toPart(h.at.point), ...(h.around ? { around: { value: AROUND_MM, unit: 'mm' } } : {}) })
  const forces = pushes.map(newtons)
  if (!held.length || !pushes.length || forces.some((f) => f === null)) return null
  const falls = pushes.length === 1 ? pushes[0]!.falls : undefined
  if (falls !== undefined && drop(falls) === null) return null
  return {
    part_id: partId, safety, held: held.map(place),
    pushes: pushes.map((p, i) => ({ ...place(p), force: { value: forces[i]!, unit: 'N' }, ...(p.way === 'into' ? {} : { direction: DIRECTION[p.way] }), ...(falls === undefined ? {} : { falls_from: { value: drop(falls)!, unit: 'cm' } }) })),
  }
}

/** The file that the tool writes for this view. */
interface Packed {
  part_id: string; points: string; triangles: string; moved: string; used: string; safety: number; holds: number; most_moved: number
  weakest: [number, number, number]; force: number; blow?: number | null; layers: boolean; layers_part_first: boolean; advice: string[]
}
export interface StrengthResult extends Omit<Packed, 'points' | 'triangles' | 'moved' | 'used'> {
  points: Float32Array; triangles: Uint32Array; moved: Float32Array; used: Float32Array
}

const bytes = (s: string): ArrayBuffer => Uint8Array.from(atob(s), (c) => c.charCodeAt(0)).buffer
export function readResult(file: ArrayBuffer): StrengthResult {
  const p = JSON.parse(new TextDecoder().decode(file)) as Packed
  return {
    ...p, points: new Float32Array(bytes(p.points)), triangles: new Uint32Array(bytes(p.triangles)),
    moved: new Float32Array(bytes(p.moved)), used: new Float32Array(bytes(p.used)),
  }
}

/** Share of what the material holds, and its colour. The yellow sits at the limit that the user asked for. */
export const stops = (safety: number): [number, string][] => [[0, '#2458a8'], [0.5 / safety, '#37c0b0'], [1 / safety, '#f0cf56'], [Math.max(1, 1.01 / safety), '#ff3b2e']]
export function colorOf(used: number, safety: number, out = new Color()): Color {
  const list = stops(safety)
  for (let i = 1; i < list.length; i++) {
    const [a, from] = list[i - 1]!
    const [b, to] = list[i]!
    if (used <= b) return out.set(from).lerp(new Color(to), Math.max(0, (used - a) / (b - a)))
  }
  return out.set(list.at(-1)![1])
}

/** How much larger the bend is drawn, so that it can be seen: the largest is a tenth of the part. */
export function exaggeration(r: StrengthResult): number {
  let low = [Infinity, Infinity, Infinity]
  let high = [-Infinity, -Infinity, -Infinity]
  for (let i = 0; i < r.points.length; i += 3) {
    low = low.map((v, k) => Math.min(v, r.points[i + k]!))
    high = high.map((v, k) => Math.max(v, r.points[i + k]!))
  }
  const size = Math.hypot(...high.map((v, k) => v - low[k]!))
  const factor = r.most_moved > 0 ? (0.1 * size) / r.most_moved : 1
  if (factor < 1) return 1
  const step = 10 ** Math.floor(Math.log10(factor))
  return Math.floor(factor / step) * step
}

/** The coloured surface in the frame of the 3D files: metres, with y up. `target` is where each point goes when bent. */
export function strengthGeometry(r: StrengthResult): { geometry: BufferGeometry; rest: Float32Array; move: Float32Array } {
  const n = r.points.length / 3
  const rest = new Float32Array(n * 3)
  const move = new Float32Array(n * 3)
  const colors = new Float32Array(n * 3)
  const c = new Color()
  for (let i = 0; i < n; i++) {
    for (const [from, to] of [[r.points, rest], [r.moved, move]] as const) {
      to[3 * i] = from[3 * i]! / 1000
      to[3 * i + 1] = from[3 * i + 2]! / 1000
      to[3 * i + 2] = -from[3 * i + 1]! / 1000
    }
    colorOf(r.used[i]!, r.safety, c).toArray(colors, 3 * i)
  }
  const geometry = new BufferGeometry()
  geometry.setAttribute('position', new BufferAttribute(rest.slice(), 3))
  geometry.setAttribute('color', new BufferAttribute(colors, 3))
  geometry.setIndex(new BufferAttribute(r.triangles, 1))
  return { geometry, rest, move }
}
