// The floor that a machine on wheels drives over, from `machine_get`. Places are in metres: x and y as in Forge, and
// the scene has y up, so (x, y) on the floor is (x, 0, -y) there.
import { Box3, Matrix4, Vector3 } from 'three'
import type { Assembly, Quantity } from '@/types/forge'
import { flownTo } from './flight'
import type { RunFrames } from './frames'
import { jointPositions, type Kinematics } from './kinematics'
import { courseOf } from './track'
import { toBase } from './units'

interface Path { value: [number, number][]; unit: string }
export interface FloorBox { id: string; x: Quantity; y: Quantity; width: Quantity; depth: Quantity; height: Quantity; turned: Quantity }
export interface FloorWheel { joint_id: string; diameter: Quantity | null; grip: number | null }
export interface Floor {
  wheels: FloorWheel[]; rests: string[]; grip: number; slide: number
  start: { x: Quantity; y: Quantity; turned: Quantity }
  room: { width: Quantity; depth: Quantity } | null
  boxes: FloorBox[]
  walls: { id: string; path: Path; height: Quantity }[]
  lines: { path: Path; width: Quantity; smooth: boolean; closed: boolean }[]
}
export interface FloorOut {
  floor: Floor; works: boolean; wheels: { joint_id: string; diameter: Quantity }[]; outline: [number, number][]; level: Quantity; controls: string[]
}
/** A box that somebody moved during a recording: when, and where to along one axis, in m. */
export interface Move { at: number; id: string; axis: 'x' | 'y'; to: number }
/** What a recording keeps. Older ones have no moves. */
export type RecordedFloor = FloorOut & { moves?: Move[] }

/** Where the moved boxes stand at a time of a recording, in m. */
export function placesAt(out: RecordedFloor, t: number): Record<string, [number, number]> {
  const places: Record<string, [number, number]> = {}
  for (const m of out.moves ?? []) {
    const box = m.at <= t && out.floor.boxes.find((b) => b.id === m.id)
    if (!box) continue
    const at = (places[m.id] ??= [toBase(box.x), toBase(box.y)])
    at[m.axis === 'x' ? 0 : 1] = m.to
  }
  return places
}
export const RESTART = 'floor:restart'
const THICK = 0.01
/** In metres: what no small machine does in one sample of 5 ms. Then somebody has put it back at the start. */
export const JUMP = 0.02
/** What flies may be faster than anything on wheels. */
export const jumpOf = (run: RunFrames): number => (run.index.has('flight(x)') ? 0.3 : JUMP)
const ROOM_HEIGHT = 0.15

/** Something with four straight sides on the floor. `turned` counts from x towards y. */
export interface Slab { key: string; x: number; y: number; wide: number; deep: number; high: number; turned: number }

export const pathPoints = (p: Path): [number, number][] => p.value.map(([x, y]) => [toBase({ value: x, unit: p.unit }), toBase({ value: y, unit: p.unit })])

function along(key: string, points: [number, number][], thick: number, high: number): Slab[] {
  return points.slice(1).map(([x, y], n) => {
    const [a, b] = points[n]!
    return { key: `${key}-${n}`, x: (a + x) / 2, y: (b + y) / 2, wide: Math.hypot(x - a, y - b) + thick, deep: thick, high, turned: Math.atan2(y - b, x - a) }
  })
}

export function wallsOf(f: Floor): Slab[] {
  const out = f.walls.flatMap((w) => along(w.id, pathPoints(w.path), THICK, toBase(w.height)))
  if (!f.room) return out
  const x = (toBase(f.room.width) + THICK) / 2
  const y = (toBase(f.room.depth) + THICK) / 2
  return [...out, ...along('room', [[-x, -y], [x, -y], [x, y], [-x, y], [-x, -y]], THICK, ROOM_HEIGHT)]
}

export const linesOf = (f: Floor): Slab[] => f.lines.flatMap((l, n) => along(`line-${n}`, courseOf(pathPoints(l.path).map(([x, y]) => [x * 1000, y * 1000]), l.smooth, l.closed).map(([x, y]) => [x / 1000, y / 1000]), toBase(l.width), 0))

/** The bright floor that dark lines need: the room, or some space around the lines. */
export function brightFloor(f: Floor): { x: number; y: number; wide: number; deep: number } {
  if (f.room) return { x: 0, y: 0, wide: toBase(f.room.width), deep: toBase(f.room.depth) }
  const all = f.lines.flatMap((l) => pathPoints(l.path))
  const [xs, ys] = [all.map((p) => p[0]), all.map((p) => p[1])]
  const [a, b, c, d] = [Math.min(...xs), Math.max(...xs), Math.min(...ys), Math.max(...ys)]
  return { x: (a + b) / 2, y: (c + d) / 2, wide: b - a + 0.3, deep: d - c + 0.3 }
}

export const boxSlab = (b: FloorBox): Slab => ({
  key: b.id, x: toBase(b.x), y: toBase(b.y), wide: toBase(b.width), deep: toBase(b.depth), high: toBase(b.height), turned: toBase(b.turned),
})

/** Moves everything of the machine from where it was put together to its place on the floor. */
export const onFloor = (x: number, y: number, turned: number): Matrix4 => new Matrix4().makeRotationY(turned).setPosition(x, 0, -y)

export const atStart = (f: Floor): Matrix4 => onFloor(toBase(f.start.x), toBase(f.start.y), toBase(f.start.turned))

/** Where a run has the machine at a time, on the floor or in the air, or null if it stands still in its place. */
export function driven(run: RunFrames, t: number): { x: number; y: number; up: number; turned: number; matrix: Matrix4 } | null {
  if (!run.index.has('floor(x)') || !run.count) return flownTo(run, t)
  const [x, y, turned] = ['floor(x)', 'floor(y)', 'floor(turn)'].map((c) => run.value(c, t)) as [number, number, number]
  return Number.isFinite(x) ? { x, y, up: 0, turned, matrix: onFloor(x, y, turned) } : null
}

/** Where a run has every part, also when the whole machine drives or flies. */
export function placed(kin: Kinematics, a: Assembly, run: RunFrames, t: number): Map<string, Matrix4> {
  const pose = kin.pose(jointPositions(a, run, t))
  const at = driven(run, t)
  // The poses at home belong to the assembly, so they mustn't change.
  return at ? new Map([...pose].map(([id, m]) => [id, new Matrix4().multiplyMatrices(at.matrix, m)])) : pose
}

/** Whether the whole machine moves in this run, and not only its joints. */
export const moves = (run: RunFrames): boolean => run.index.has('floor(x)') || run.index.has('flight(x)')

/** Everywhere that a recorded machine has been. */
export function pathBounds(run: RunFrames | undefined, machine: Box3): Box3 {
  if (!run || !moves(run)) return machine
  const all = new Box3()
  const every = Math.max(1, Math.floor(run.count / 200))
  for (let n = 0; n < run.count; n += every) { const at = driven(run, n * run.dt); if (at) all.union(machine.clone().applyMatrix4(at.matrix)) }
  return all.isEmpty() ? machine : all
}

/** What the camera should show: the room and everything in it, or else the machine with some floor around it. */
export function floorBounds(f: Floor, level: number, machine: Box3): Box3 {
  const all = machine.clone().applyMatrix4(atStart(f))
  for (const s of [...wallsOf(f), ...linesOf(f), ...f.boxes.map(boxSlab)]) {
    const reach = new Matrix4().makeRotationY(s.turned).setPosition(s.x, level, -s.y)
    all.union(new Box3(new Vector3(-s.wide / 2, 0, -s.deep / 2), new Vector3(s.wide / 2, s.high, s.deep / 2)).applyMatrix4(reach))
  }
  if (!f.room) { all.min.x -= 0.2; all.max.x += 0.2; all.min.z -= 0.2; all.max.z += 0.2 }
  return all
}

function step(run: RunFrames, n: number): number {
  const [a, b] = [driven(run, n * run.dt), driven(run, (n + 1) * run.dt)]
  const far = a && b ? Math.hypot(b.x - a.x, b.y - a.y, b.up - a.up) : 0
  return far < jumpOf(run) ? far : 0
}

/** Metres per second, over the last tenth of a second. */
export function speedAt(run: RunFrames, t: number): number {
  const end = Math.min(run.count - 1, Math.floor(t / run.dt))
  const from = Math.max(0, end - Math.max(1, Math.round(0.1 / run.dt)))
  let far = 0
  for (let n = from; n < end; n++) far += step(run, n)
  return end > from ? far / ((end - from) * run.dt) : 0
}

/** How far it has driven until each moment, for the middle of the assembly. Grows with the run. */
export class Odometer {
  private far = 0
  private at = 0
  constructor(private readonly run: RunFrames) {}
  until(t: number): number {
    const end = Math.min(this.run.count - 1, Math.floor(t / this.run.dt))
    if (end < this.at) { this.at = 0; this.far = 0 }
    for (; this.at < end; this.at++) this.far += step(this.run, this.at)
    return this.far
  }
}
