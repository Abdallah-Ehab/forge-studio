// A floor that a person draws: a room, boxes, walls, dark lines and the start. All in mm and degrees, with x to the right and y up.
import type { Floor, FloorBox } from './floor'
import { toBase } from './units'
import type { Quantity } from '@/types/forge'

export type Point = [number, number]
export interface Line { points: Point[]; width: number; smooth: boolean; closed: boolean }
export interface Wall { id: string; points: Point[]; height: number }
export interface Box { id: string; x: number; y: number; width: number; depth: number; height: number; turned: number }
export interface Place { x: number; y: number; turned: number }
export interface Track { room: { width: number; depth: number } | null; start: Place; boxes: Box[]; walls: Wall[]; lines: Line[] }

export const MOST_POINTS = 200
export const MOST = { box: 30, wall: 30, line: 20 }
export const MOST_FAR = 20_000 // from the middle, where the floor ends
export const SNAP = 10

const STEP = 20
/** A line as it lies on the floor. `course` in driving.py makes the same one, which is what the sensors see. */
export function courseOf(at: Point[], smooth: boolean, closed: boolean): Point[] {
  return pieces(at, smooth, closed).flatMap((p, i) => (i ? p.slice(1) : p))
}

/** The same, one piece for each point and the next. */
function pieces(at: Point[], smooth: boolean, closed: boolean): Point[][] {
  const ring = closed && at.length > 2
  const last = at.length - 1
  if (last < 0) return []
  if (last === 0) return [[at[0]!]]
  const get = (i: number) => (ring ? at[(i + at.length) % at.length]! : at[Math.min(Math.max(i, 0), last)]!)
  return Array.from({ length: ring ? at.length : last }, (_, i) => {
    const [a, b, c, d] = [get(i - 1), get(i), get(i + 1), get(i + 2)]
    if (!smooth || at.length < 3) return [b, c]
    const steps = Math.min(24, Math.max(4, Math.ceil(Math.hypot(c[0] - b[0], c[1] - b[1]) / STEP - 1e-9)))
    return [b, ...Array.from({ length: steps }, (_, n): Point => {
      const t = (n + 1) / steps
      const w = [(-t + 2 * t ** 2 - t ** 3) / 2, (2 - 5 * t ** 2 + 3 * t ** 3) / 2, (t + 4 * t ** 2 - 3 * t ** 3) / 2, (-(t ** 2) + t ** 3) / 2] as const
      return [w[0] * a[0] + w[1] * b[0] + w[2] * c[0] + w[3] * d[0], w[0] * a[1] + w[1] * b[1] + w[2] * c[1] + w[3] * d[1]]
    })]
  })
}

/** How far a place is from a line, and where in its points a new one would go there. */
export function nearest(line: Pick<Line, 'points' | 'smooth' | 'closed'>, p: Point): { far: number; index: number } {
  let best = { far: Infinity, index: line.points.length }
  pieces(line.points, line.smooth, line.closed).forEach((piece, i) => piece.slice(1).forEach((b, n) => {
    const a = piece[n]!
    const [dx, dy] = [b[0] - a[0], b[1] - a[1]]
    const t = Math.max(0, Math.min(1, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / (dx * dx + dy * dy || 1)))
    const far = Math.hypot(a[0] + t * dx - p[0], a[1] + t * dy - p[1])
    if (far < best.far) best = { far, index: i + 1 }
  }))
  return best
}

const RAD = Math.PI / 180
const tidy = (v: number) => Math.round(v * 10) / 10 + 0
export const snap = (v: number): number => Math.max(-MOST_FAR, Math.min(MOST_FAR, Math.round(v / SNAP) * SNAP)) + 0

/** From a box's own directions to the floor. */
export function out(b: Place, [x, y]: Point): Point {
  const [c, s] = [Math.cos(b.turned * RAD), Math.sin(b.turned * RAD)]
  return [b.x + c * x - s * y, b.y + s * x + c * y]
}
/** From the floor to a box's own directions. */
export function into(b: Place, [x, y]: Point): Point {
  const [c, s] = [Math.cos(b.turned * RAD), Math.sin(b.turned * RAD)]
  return [c * (x - b.x) + s * (y - b.y), c * (y - b.y) - s * (x - b.x)]
}
export const CORNERS: Point[] = [[-1, -1], [1, -1], [1, 1], [-1, 1]]
export const cornersOf = (b: Box): Point[] => CORNERS.map(([i, j]) => out(b, [(i * b.width) / 2, (j * b.depth) / 2]))
export const isIn = (b: Box, p: Point): boolean => { const [x, y] = into(b, p); return Math.abs(x) <= b.width / 2 && Math.abs(y) <= b.depth / 2 }

/** Drags one corner of a box to a place. The opposite corner stays where it is. */
export function resized(b: Box, corner: number, p: Point): Box {
  const [i, j] = CORNERS[corner]!
  const fixed: Point = [(-i * b.width) / 2, (-j * b.depth) / 2]
  const [x, y] = into(b, p)
  const size = (v: number) => Math.max(SNAP, Math.round(v / SNAP) * SNAP)
  const [width, depth] = [size(i * (x - fixed[0])), size(j * (y - fixed[1]))]
  const [cx, cy] = out(b, [fixed[0] + (i * width) / 2, fixed[1] + (j * depth) / 2])
  return { ...b, width, depth, x: tidy(cx), y: tidy(cy) }
}

/** The angle from a middle to a place, in steps of 5 degrees. */
export function angleTo(from: Place, p: Point): number {
  const a = Math.round(Math.atan2(p[1] - from.y, p[0] - from.x) / RAD / 5) * 5
  return (a <= -180 ? a + 360 : a) + 0
}

export function newName(track: Track, kind: 'box' | 'wall'): string {
  const taken = new Set([...track.boxes, ...track.walls].map((x) => x.id))
  for (let n = 1; ; n++) if (!taken.has(`${kind}${n}`)) return `${kind}${n}`
}

const mm = (q: Quantity) => tidy(toBase(q) * 1000)
const q = (value: number, unit = 'mm'): Quantity => ({ value, unit })
const points = (p: { value: [number, number][]; unit: string }): Point[] => p.value.map(([x, y]) => [mm(q(x, p.unit)), mm(q(y, p.unit))])
const same = (a: unknown, b: unknown) => JSON.stringify(a) === JSON.stringify(b)

export function trackOf(f: Floor): Track {
  return {
    room: f.room && { width: mm(f.room.width), depth: mm(f.room.depth) },
    start: { x: mm(f.start.x), y: mm(f.start.y), turned: tidy(toBase(f.start.turned) / RAD) },
    boxes: f.boxes.map((b) => ({ id: b.id, x: mm(b.x), y: mm(b.y), width: mm(b.width), depth: mm(b.depth), height: mm(b.height), turned: tidy(toBase(b.turned) / RAD) })),
    walls: f.walls.map((w) => ({ id: w.id, points: points(w.path), height: mm(w.height) })),
    lines: f.lines.map((l) => ({ points: points(l.path), width: mm(l.width), smooth: l.smooth, closed: l.closed })),
  }
}

/** The floor with what was drawn. Wheels, grips and everything else stay as they are in `base`, and so do sizes that nobody changed. */
export function floorWith(base: Floor, t: Track): Floor {
  const old = trackOf(base)
  const path = (p: Point[]) => ({ value: p, unit: 'mm' })
  return {
    ...base,
    room: same(old.room, t.room) ? base.room : t.room && { width: q(t.room.width), depth: q(t.room.depth) },
    start: same(old.start, t.start) ? base.start : { x: q(t.start.x), y: q(t.start.y), turned: q(t.start.turned, 'deg') },
    boxes: t.boxes.map((b): FloorBox => {
      const i = old.boxes.findIndex((o) => same(o, b))
      return i >= 0 ? base.boxes[i]! : { id: b.id, x: q(b.x), y: q(b.y), width: q(b.width), depth: q(b.depth), height: q(b.height), turned: q(b.turned, 'deg') }
    }),
    walls: t.walls.filter((w) => w.points.length > 1).map((w) => {
      const i = old.walls.findIndex((o) => same(o, w))
      return i >= 0 ? base.walls[i]! : { id: w.id, path: path(w.points), height: q(w.height) }
    }),
    lines: t.lines.filter((l) => l.points.length > 1).map((l) => {
      const i = old.lines.findIndex((o) => same(o, l))
      return i >= 0 ? base.lines[i]! : { path: path(l.points), width: q(l.width), smooth: l.smooth, closed: l.closed }
    }),
  }
}

/** The floor with boxes where they were dragged to, in m. Boxes that are gone by now are left out. */
export function floorWithPlaces(base: Floor, places: Record<string, [number, number]>): Floor {
  return { ...base, boxes: base.boxes.map((b) => { const at = places[b.id]; return at ? { ...b, x: q(tidy(at[0] * 1000)), y: q(tidy(at[1] * 1000)) } : b }) }
}

/** Whether a place is in a shape without dents. */
export function within(shape: Point[], p: Point): boolean {
  const sides = shape.map((a, i) => { const b = shape[(i + 1) % shape.length]!; return (b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0]) })
  return shape.length > 2 && (sides.every((s) => s >= 0) || sides.every((s) => s <= 0))
}

/** Whether two shapes without dents overlap: they don't if a line fits between them. */
function overlap(a: Point[], b: Point[]): boolean {
  return ![a, b].some((shape) => shape.some((p, i) => {
    const next = shape[(i + 1) % shape.length]!
    const across: Point = [next[1] - p[1], p[0] - next[0]]
    if (!across[0] && !across[1]) return false
    const span = (s: Point[]) => s.map((v) => v[0] * across[0] + v[1] * across[1])
    const [m, n] = [span(a), span(b)]
    return Math.max(...m) <= Math.min(...n) || Math.max(...n) <= Math.min(...m)
  }))
}

/** What will probably not go well, in words. `outline` is the machine from above. */
export function doubts(t: Track, outline: Point[]): string[] {
  const found: string[] = []
  const here = outline.map((p) => out(t.start, p))
  if (here.length > 2) {
    for (const b of t.boxes) if (overlap(here, cornersOf(b))) found.push(`The machine starts inside ${b.id}.`)
    for (const w of t.walls) if (w.points.some((p, i) => i > 0 && overlap(here, [w.points[i - 1]!, p]))) found.push(`The machine starts on ${w.id}.`)
  }
  if (t.room) {
    const [x, y] = [t.room.width / 2, t.room.depth / 2]
    const outside = (p: Point) => Math.abs(p[0]) > x || Math.abs(p[1]) > y
    if (here.some(outside)) found.push('The machine doesn’t start inside the room.')
    if (t.lines.some((l) => courseOf(l.points, l.smooth, l.closed).some(outside))) found.push('A line leaves the room.')
  }
  return found
}

/** Half the width and depth of the paper that shows everything. */
export function paper(t: Track, outline: Point[]): Point {
  const all: Point[] = [...outline.map((p) => out(t.start, p)), ...t.boxes.flatMap(cornersOf), ...t.walls.flatMap((w) => w.points), ...t.lines.flatMap((l) => courseOf(l.points, l.smooth, l.closed))]
  if (t.room) all.push([t.room.width / 2, t.room.depth / 2])
  const reach = (i: 0 | 1, least: number) => Math.max(least, ...all.map((p) => Math.abs(p[i]))) * 1.06
  return [reach(0, t.room ? 0 : 750), reach(1, t.room ? 0 : 500)]
}
