import type { Quantity } from '@/types/forge'

export type XY = [number, number]
export type Side = 'top' | 'bottom'
export interface PadShape { number: string; pin: string | null; net: string | null; x: number; y: number; w: number; h: number; round: boolean; drill: number }
export interface PartShape {
  pads: PadShape[]; lines: XY[][]; dot: XY | null; room: [number, number, number, number][]
  labels: [number, number, string, boolean][]; name_at: XY
}
export interface BoardPart {
  ref: string; name: string; value: string; footprint: string; footprint_name: string; choices: string[]
  x: number; y: number; rotation: 0 | 90 | 180 | 270; fixed: boolean; for_wires: boolean; notes: string[]; sources: string[]; shape: PartShape | null
}
export interface BoardNet { name: string; kind: string; current: Quantity | null; why: string; set_by_hand: boolean; width: Quantity }
export interface PadName { ref: string; pin: string; pad: number; x: number; y: number }
export interface MissingLink { net: string; a: PadName; b: PadName }
export interface Track { net: string; layer: Side; width: number; points: XY[] }
export interface Via { net: string; x: number; y: number; diameter: number; drill: number }
export interface BoardProblem { severity: 'error' | 'warning'; text: string; refs: string[] }
export interface CheckRow { id: 'copper' | 'drc' | 'schematic'; status: 'ok' | 'warning' | 'problem' | 'not_checked'; text: string; details: string[] }
export type RulesId = 'board_maker' | 'home_etching'
export interface Board {
  exists: boolean; from_draft: boolean; stale: boolean; changes: string[]; width: Quantity | null; height: Quantity | null; rules: RulesId
  parts: BoardPart[]; without_footprint: { ref: string; name: string; choices: string[] }[]; left_out: Record<string, string>
  holes: { x: number; y: number; diameter: number }[]; nets: BoardNet[]; ground_pour: boolean; routed: boolean
  connections: number; missing: MissingLink[]; via_count: number; tracks: Track[] | null; vias: Via[] | null
  problems: BoardProblem[]; checks: CheckRow[] | null; not_checked: string[]
}
export type BoardOperation =
  | { op: 'move'; ref: string; x: Quantity; y: Quantity } | { op: 'turn'; ref: string; rotation: BoardPart['rotation'] }
  | { op: 'footprint'; ref: string; footprint: string } | { op: 'size'; width: Quantity; height: Quantity }
  | { op: 'leave_out'; ref: string; reason: string } | { op: 'put_on'; ref: string; footprint?: string }
  | { op: 'current'; net: string; current: Quantity | null } | { op: 'ground_pour'; on: boolean }

/** Parts snap to this, so that tracks pass in the middle between the pins of a header. */
export const GRID = 0.635
export const CHECKS: Record<CheckRow['id'], string> = { copper: 'Connections', drc: 'KiCad’s design rules', schematic: 'KiCad’s comparison with the circuit' }

export const mm = (value: number): Quantity => ({ value: Number(value.toFixed(4)), unit: 'mm' })
export const snap = (v: number): number => Number((Math.round(v / GRID) * GRID).toFixed(4))

/** Turns a point of a part like the board does: anticlockwise, with y pointing down. */
export function turned([x, y]: XY, rotation: number): XY {
  const [c, s] = ({ 0: [1, 0], 90: [0, 1], 180: [-1, 0], 270: [0, -1] } as Record<number, XY>)[rotation]!
  return [x * c + y * s, y * c - x * s]
}

/** The board while a part is being moved. Its tracks are gone, because they no longer fit, and its threads follow. */
export function withMoved(board: Board, ref: string, x: number, y: number): Board {
  const part = board.parts.find((p) => p.ref === ref)
  if (!part || (part.x === x && part.y === y)) return board
  const [dx, dy] = [x - part.x, y - part.y]
  const nets = new Set(part.shape?.pads.map((p) => p.net))
  const follow = (p: PadName): PadName => (p.ref === ref ? { ...p, x: p.x + dx, y: p.y + dy } : p)
  return {
    ...board,
    parts: board.parts.map((p) => (p === part ? { ...p, x, y } : p)),
    missing: board.missing.map((m) => ({ ...m, a: follow(m.a), b: follow(m.b) })),
    tracks: board.tracks?.filter((t) => !nets.has(t.net)) ?? null,
    vias: board.vias?.filter((v) => !nets.has(v.net)) ?? null,
  }
}

/** One sentence about how far the board is. */
export function progress(b: Board): string {
  if (!b.connections) return 'Nothing on this board has to be connected.'
  const open = b.missing.length
  if (!open) return `All ${b.connections} connections have a track.`
  if (!b.tracks?.length) return `No tracks yet. ${b.connections} connections to make.`
  return `${open} of ${b.connections} connections have no track.`
}
