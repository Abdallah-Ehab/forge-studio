import type { Layout, Piece, Pt, Route } from './graph'
import type { Circuit, EventPayloads, Quantity, SimCheck } from '@/types/forge'

export interface PinSetting { level: 'off' | 'low' | 'high' | 'pwm' | 'pullup'; duty: number; frequency: Quantity }
export type ControlValue = boolean | number | PinSetting | string
export interface Control {
  id: string; ref: string; label: string; kind: 'switch' | 'button' | 'slider' | 'keys' | 'pin'; value: ControlValue
  minimum: number | null; maximum: number | null; unit: string; names: [string, string] | null; reading: boolean
  step?: number | null; logarithmic?: boolean; keys?: string[]
}
export interface Bench { circuit: Circuit; controls: Control[]; duration: Quantity; changes: string[]; design_changed: boolean; can_undo: boolean; can_redo: boolean }
export interface BenchRun {
  bench: Bench; error: string | null; problems: string[]; unfinished: string[]; checks: SimCheck[]
  levels: { channel: string; final: Quantity; peak: Quantity }[]
  assumptions: string[]; changed_at: Quantity | null; frames: EventPayloads['sim.frame_batch'][]
}

/** Whether clicking the part in the drawing operates this control. */
export const isContact = (c: Control): boolean => (c.kind === 'switch' || c.kind === 'button') && c.id === `${c.ref}.active`

/** The newest value of every control that waits to be sent. */
export type Pending = Map<string, ControlValue>

export type Change = { control: string; value: ControlValue }
const slides = (v: ControlValue) => typeof v === 'number' || (typeof v === 'object' && v.level === 'pwm')

/** Adds what the user did to what still waits. A press and its release both count, but of a slider only the last place, unless
 * `each` of them counts, as with a key that is tapped. */
export function addChange(waiting: Change[], control: string, value: ControlValue, each = false): Change[] {
  const at = waiting.findLastIndex((c) => c.control === control)
  const change = { control, value }
  return !each && at >= 0 && slides(value) && slides(waiting[at]!.value) ? waiting.with(at, change) : [...waiting, change]
}

/** What to send now. The server keeps only the last place of a slider, so a second one waits for the next time. */
export function firstOf(waiting: Change[]): { now: Change[]; later: Change[] } {
  const seen = new Set<string>()
  const [now, later]: [Change[], Change[]] = [[], []]
  for (const c of waiting) {
    ;(slides(c.value) && seen.has(c.control) ? later : now).push(c)
    seen.add(c.control)
  }
  return { now, later }
}

/** What the user has set, even if the server hasn't answered yet. */
export function withPending(bench: Bench, pending: Pending): Bench {
  if (!pending.size) return bench
  const controls = bench.controls.map((c) => (pending.has(c.id) ? { ...c, value: pending.get(c.id)! } : c))
  const active = new Map(controls.filter(isContact).map((c) => [c.ref, c.value === true]))
  const components = bench.circuit.components.map((c) =>
    active.has(c.ref) && c.params.active !== active.get(c.ref) ? { ...c, params: { ...c.params, active: active.get(c.ref)! } } : c)
  return { ...bench, controls, circuit: { ...bench.circuit, components } }
}

/** Scales only grow while the user plays, so that more current also looks like more. */
export interface Scales { volts: [number, number]; amps: number; watts: number }
export function grow(old: Scales | null, levels: BenchRun['levels'], watts: number): Scales {
  const volts = levels.filter((l) => l.channel.startsWith('V')).map((l) => l.final.value)
  const amps = levels.filter((l) => l.channel.startsWith('I')).map((l) => Math.abs(l.final.value))
  return {
    volts: [Math.min(0, old?.volts[0] ?? 0, ...volts), Math.max(1, old?.volts[1] ?? 0, ...volts)],
    amps: Math.max(1e-6, old?.amps ?? 0, ...amps),
    watts: Math.max(1e-9, old?.watts ?? 0, watts),
  }
}

export type Operation =
  | { op: 'add'; part_id: string; x: number; y: number; value?: Quantity } | { op: 'move'; ref: string; x: number; y: number }
  | { op: 'rotate'; ref: string } | { op: 'remove'; ref: string } | { op: 'set_value'; ref: string; value: Quantity }
  | { op: 'connect'; a: string; b: string } | { op: 'ground'; pin: string } | { op: 'cut'; net: string; pins: string[] } | { op: 'undo' } | { op: 'redo' }

/** Moving and turning parts doesn't change what the circuit does. */
export const isCosmetic = (o: Operation): boolean => o.op === 'move' || o.op === 'rotate'

/** Cutting this piece of wire takes these pins off the net. */
export function cutAt(route: Route, piece: Piece): Operation | null {
  const pins = piece.far.map((i) => route.pins[i]!).map((p) => `${p.ref}.${p.pin}`)
  return pins.length && (route.ground || pins.length < route.pins.length) ? { op: 'cut', net: route.net.name, pins } : null
}

export type Target = { pin: string; at: Pt }
/** The pin under the mouse, or else a pin of the wire under it. */
export function wireTarget(layout: Layout, at: Pt, from: string, reach = 14): Target | null {
  let best: Target | null = null
  let near = reach
  for (const p of layout.placed) for (const q of p.pins) {
    const d = Math.hypot(q.x - at.x, q.y - at.y)
    if (d < near && `${p.c.ref}.${q.id}` !== from) { near = d; best = { pin: `${p.c.ref}.${q.id}`, at: q } }
  }
  if (best) return best
  near = reach * 0.7
  for (const r of layout.routes) for (const { a, b } of r.pieces) {
    const x = Math.max(Math.min(a.x, b.x), Math.min(Math.max(a.x, b.x), at.x))
    const y = Math.max(Math.min(a.y, b.y), Math.min(Math.max(a.y, b.y), at.y))
    const d = Math.hypot(x - at.x, y - at.y)
    const pin = r.pins.find((p) => `${p.ref}.${p.pin}` !== from)
    if (d < near && pin) { near = d; best = { pin: `${pin.ref}.${pin.pin}`, at: { x, y } } }
  }
  return best
}

/** The place nearest to `near`, in px, where a new part covers nothing. */
export function freeSpot(layout: Layout, near: Pt, w = 100, h = 80): Pt {
  const free = (x: number, y: number) => layout.placed.every((p) => x + w / 2 < p.box.x0 || x - w / 2 > p.box.x1 || y + h / 2 < p.box.y0 - 30 || y - h / 2 - 30 > p.box.y1)
  const snap = (v: number) => Math.round(v / 20) * 20
  for (let ring = 0; ring < 40; ring++) {
    for (let i = 0; i < Math.max(1, ring * 6); i++) {
      const angle = (i / Math.max(1, ring * 6)) * 2 * Math.PI
      const [x, y] = [snap(near.x + Math.cos(angle) * ring * 40), snap(near.y + Math.sin(angle) * ring * 40)]
      if (free(x, y)) return { x, y }
    }
  }
  return near
}

const PREFIX: Record<string, string> = { p: 'p', n: 'n', u: 'u', µ: 'u', μ: 'u', m: 'm', k: 'k', K: 'k', M: 'M', G: 'G' }
const BASE: Record<string, { unit: string; words: RegExp }> = {
  resistor: { unit: 'ohm', words: /^(ohms?|Ω|Ω|R)?$/i }, capacitor: { unit: 'F', words: /^(F|farads?)?$/i }, inductor: { unit: 'H', words: /^(H|henr(y|ies))?$/i },
}
/** "4.7k", "10 uF" or "220" as a quantity, or null if it doesn't make sense for this kind of part. */
export function parseValue(text: string, kind: string): Quantity | null {
  const base = BASE[kind]
  const m = /^\s*(\d+(?:[.,]\d+)?|[.,]\d+)\s*(.*?)\s*$/.exec(text)
  if (!base || !m) return null
  const value = Number(m[1]!.replace(',', '.'))
  const rest = m[2]!
  if (!(value > 0)) return null
  if (base.words.test(rest)) return { value, unit: base.unit }
  const prefix = PREFIX[rest[0]!]
  return prefix && base.words.test(rest.slice(1).trim()) ? { value, unit: `${prefix}${base.unit}` } : null
}
