// Schematic geometry: symbol outlines, pin positions, orthogonal wire routing, and which pin currents each wire
// piece carries. Pure functions, shared by the schematic and the circuit simulation.
import type { Circuit, ComponentInstance, Net } from '@/types/forge'

export const GRID = 10
export interface Pt { x: number; y: number }
export type SymbolKind = 'resistor' | 'capacitor' | 'inductor' | 'led' | 'diode' | 'motor' | 'source' | 'switch' | 'chip'
export interface PlacedPin { id: string; name: string; x: number; y: number; dir: Pt }
export interface Placed {
  c: ComponentInstance; kind: SymbolKind; x: number; y: number; w: number; h: number; rotation: number; mirrored: boolean
  pins: PlacedPin[]
  /** Bounds in schematic coordinates. */
  box: { x0: number; y0: number; x1: number; y1: number }
}

export function symbolKind(c: ComponentInstance): SymbolKind {
  if (c.pins.length !== 2) return 'chip'
  const id = `${c.component_id} ${String(typeof c.value === 'string' ? c.value : '')}`.toLowerCase()
  if (c.category === 'motor') return 'motor'
  if (c.category === 'switch') return 'switch'
  if (c.category === 'semiconductor') return /led|^kingbright-/.test(id) ? 'led' : 'diode'
  if (c.category === 'power') return 'source'
  if (c.category === 'passive') {
    const unit = typeof c.value === 'object' && c.value ? c.value.unit : ''
    if (/(farad|^[munp]?F$)/.test(unit) || /cap/.test(id)) return 'capacitor'
    if (/(henry|^[munp]?H$)/.test(unit) || /induct/.test(id)) return 'inductor'
    return 'resistor'
  }
  return 'chip'
}

const LEFT = new Set(['power_in', 'input'])
const RIGHT = new Set(['output', 'power_out'])

/** Pin positions around the origin, before rotation. Outputs go right, everything else left; sides are balanced. */
function localPins(c: ComponentInstance, kind: SymbolKind): { pins: PlacedPin[]; w: number; h: number } {
  if (kind !== 'chip') {
    const half = kind === 'motor' || kind === 'source' ? 40 : 30
    return {
      w: half * 2, h: kind === 'motor' || kind === 'source' ? 44 : 24,
      pins: c.pins.map((p, i) => ({ id: p.id, name: p.name || p.id, x: i ? half : -half, y: 0, dir: { x: i ? 1 : -1, y: 0 } })),
    }
  }
  const left: typeof c.pins = []
  const right: typeof c.pins = []
  for (const p of c.pins) {
    if (LEFT.has(p.kind)) left.push(p)
    else if (RIGHT.has(p.kind)) right.push(p)
  }
  for (const p of c.pins) if (!LEFT.has(p.kind) && !RIGHT.has(p.kind)) (left.length <= right.length ? left : right).push(p)
  const rows = Math.max(left.length, right.length, 1)
  const h = rows * 20 + 20
  const chars = Math.max(...c.pins.map((p) => (p.name || p.id).length), 2)
  const half = Math.max(40, Math.ceil((chars * 8 + 14) / 10) * 10)
  const put = (list: typeof c.pins, side: 1 | -1): PlacedPin[] =>
    list.map((p, i) => ({ id: p.id, name: p.name || p.id, x: side * (half + 10), y: -h / 2 + 20 + i * 20, dir: { x: side, y: 0 } }))
  return { w: half * 2, h, pins: [...put(left, -1), ...put(right, 1)] }
}

/** Upright two-pin parts carry their name on the right; everything else has it above. */
export const labelBeside = (p: Placed): boolean => p.kind !== 'chip' && p.rotation % 180 !== 0

const snap = (v: number): number => Math.round(v / GRID) * GRID

export function place(c: ComponentInstance, at?: Pt): Placed {
  const kind = symbolKind(c)
  const { pins, w, h } = localPins(c, kind)
  const rotation = c.position?.rotation ?? 0
  const mirrored = c.position?.mirrored ?? false
  const x = snap(c.position ? c.position.x * GRID * 2 : (at?.x ?? 0))
  const y = snap(c.position ? c.position.y * GRID * 2 : (at?.y ?? 0))
  const rad = (rotation * Math.PI) / 180
  const cos = Math.round(Math.cos(rad))
  const sin = Math.round(Math.sin(rad))
  const turn = (p: Pt): Pt => { const px = mirrored ? -p.x : p.x; return { x: px * cos - p.y * sin, y: px * sin + p.y * cos } }
  const placed = pins.map((p) => { const t = turn(p); return { ...p, x: x + t.x, y: y + t.y, dir: turn(p.dir) } })
  const [bw, bh] = rotation % 180 ? [h, w] : [w, h]
  return { c, kind, x, y, w, h, rotation, mirrored, pins: placed, box: { x0: x - bw / 2, y0: y - bh / 2, x1: x + bw / 2, y1: y + bh / 2 } }
}

// --- Routing ---------------------------------------------------------------------------------------

export interface NetPinAt { ref: string; pin: string; x: number; y: number; dir: Pt }
/** One straight piece of wire. `far` lists the pins on the `b` side, so current a→b is what flows into them. */
export interface Piece { a: Pt; b: Pt; far: number[] }
export interface Route { net: Net; pins: NetPinAt[]; pieces: Piece[]; ground: boolean; label: Pt | null }
export interface Layout { placed: Placed[]; byRef: Map<string, Placed>; routes: Route[]; bounds: { x: number; y: number; w: number; h: number } }

export const isGround = (n: Net): boolean => n.kind === 'ground' || n.name === '0' || n.name.toUpperCase() === 'GND'

const DIRS: Pt[] = [{ x: 1, y: 0 }, { x: 0, y: 1 }, { x: -1, y: 0 }, { x: 0, y: -1 }]

class Heap {
  private k: number[] = []
  private v: number[] = []
  get size(): number { return this.k.length }
  push(key: number, val: number): void {
    let i = this.k.length
    this.k.push(key); this.v.push(val)
    while (i) {
      const p = (i - 1) >> 1
      if (this.k[p]! <= key) break
      this.k[i] = this.k[p]!; this.v[i] = this.v[p]!
      i = p
    }
    this.k[i] = key; this.v[i] = val
  }
  pop(): number {
    const top = this.v[0]!
    const key = this.k.pop()!
    const val = this.v.pop()!
    const n = this.k.length
    if (n) {
      let i = 0
      for (;;) {
        let c = 2 * i + 1
        if (c >= n) break
        if (c + 1 < n && this.k[c + 1]! < this.k[c]!) c++
        if (this.k[c]! >= key) break
        this.k[i] = this.k[c]!; this.v[i] = this.v[c]!
        i = c
      }
      this.k[i] = key; this.v[i] = val
    }
    return top
  }
}

/** Grid cells: which net already uses a cell horizontally or vertically, and where symbols are. */
class Board {
  readonly cols: number
  readonly rows: number
  readonly blocked: Uint8Array
  readonly costly: Uint8Array
  readonly horizontal: Int32Array
  readonly vertical: Int32Array
  private readonly g: Float64Array
  private readonly from: Int32Array
  private readonly seen: Int32Array
  private round = 0

  constructor(readonly x0: number, readonly y0: number, x1: number, y1: number) {
    this.cols = Math.round((x1 - x0) / GRID) + 1
    this.rows = Math.round((y1 - y0) / GRID) + 1
    const n = this.cols * this.rows
    this.blocked = new Uint8Array(n)
    this.costly = new Uint8Array(n)
    this.horizontal = new Int32Array(n).fill(-1)
    this.vertical = new Int32Array(n).fill(-1)
    this.g = new Float64Array(n * 4)
    this.from = new Int32Array(n * 4)
    this.seen = new Int32Array(n * 4)
  }
  cell(p: Pt): number { return Math.round((p.y - this.y0) / GRID) * this.cols + Math.round((p.x - this.x0) / GRID) }
  point(c: number): Pt { return { x: this.x0 + (c % this.cols) * GRID, y: this.y0 + Math.floor(c / this.cols) * GRID } }

  /** A* from a pin to the nearest cell of `goal`. Returns cells from the pin to the goal, or null. */
  search(start: number, dir: number, goal: Set<number>, net: number): number[] | null {
    this.round++
    const goals = [...goal].map((c) => [c % this.cols, Math.floor(c / this.cols)] as const)
    // For wide trees, a bounding box keeps the estimate cheap and still never too high.
    const gx0 = Math.min(...goals.map((q) => q[0])), gx1 = Math.max(...goals.map((q) => q[0]))
    const gy0 = Math.min(...goals.map((q) => q[1])), gy1 = Math.max(...goals.map((q) => q[1]))
    const est = (c: number): number => {
      const x = c % this.cols
      const y = Math.floor(c / this.cols)
      return Math.max(gx0 - x, 0, x - gx1) + Math.max(gy0 - y, 0, y - gy1)
    }
    const heap = new Heap()
    const s0 = start * 4 + dir
    this.g[s0] = 0; this.from[s0] = -1; this.seen[s0] = this.round
    heap.push(est(start), s0)
    while (heap.size) {
      const s = heap.pop()
      const c = s >> 2
      const d = s & 3
      if (goal.has(c)) {
        const path: number[] = []
        for (let k = s; k !== -1; k = this.from[k]!) path.push(k >> 2)
        return path.reverse()
      }
      const x = c % this.cols
      const y = Math.floor(c / this.cols)
      for (let nd = 0; nd < 4; nd++) {
        if (((nd + 2) & 3) === d) continue
        const nx = x + DIRS[nd]!.x
        const ny = y + DIRS[nd]!.y
        if (nx < 0 || ny < 0 || nx >= this.cols || ny >= this.rows) continue
        const nc = ny * this.cols + nx
        if (this.blocked[nc] && !goal.has(nc)) continue
        const along = nd & 1 ? this.vertical : this.horizontal
        const across = nd & 1 ? this.horizontal : this.vertical
        let cost = 1 + (nd === d ? 0 : 6)
        if (this.costly[nc]) cost += 25
        if (along[nc] !== -1 && along[nc] !== net) cost += 60 // never run on top of another net if avoidable
        if (across[nc] !== -1 && across[nc] !== net) cost += 5
        const ns = nc * 4 + nd
        const g = this.g[s]! + cost
        if (this.seen[ns] === this.round && this.g[ns]! <= g) continue
        this.seen[ns] = this.round
        this.g[ns] = g
        this.from[ns] = s
        heap.push(g + est(nc), ns)
      }
    }
    return null
  }
}

const pairKey = (a: number, b: number): string => (a < b ? `${a}_${b}` : `${b}_${a}`)

/** Joins the pins of one net into a tree on the grid, then merges straight runs into pieces. */
function routeNet(board: Board, pins: NetPinAt[], id: number): Piece[] {
  const links = new Map<number, Set<number>>()
  const link = (a: number, b: number) => {
    if (a === b) return
    ;(links.get(a) ?? links.set(a, new Set()).get(a)!).add(b)
    ;(links.get(b) ?? links.set(b, new Set()).get(b)!).add(a)
  }
  const cells = pins.map((p) => board.cell(p))
  const tree = new Set<number>([cells[0]!])
  // Nearest pins first gives short trees.
  const rest = pins.map((_, i) => i).slice(1)
    .sort((a, b) => dist(pins[a]!, pins[0]!) - dist(pins[b]!, pins[0]!))
  for (const i of rest) {
    const p = pins[i]!
    const start = cells[i]!
    if (tree.has(start)) continue
    const dir = Math.max(0, DIRS.findIndex((d) => d.x === p.dir.x && d.y === p.dir.y))
    const path = board.search(start, dir, tree, id) ?? [start, cells[0]!]
    for (let k = 0; k < path.length; k++) {
      const c = path[k]!
      tree.add(c)
      if (k) {
        link(path[k - 1]!, c)
        const horiz = Math.abs(c - path[k - 1]!) === 1
        ;(horiz ? board.horizontal : board.vertical)[c] = id
        ;(horiz ? board.horizontal : board.vertical)[path[k - 1]!] = id
      }
    }
  }
  return toPieces(board, links, cells)
}
const dist = (a: Pt, b: Pt): number => Math.abs(a.x - b.x) + Math.abs(a.y - b.y)

function toPieces(board: Board, links: Map<number, Set<number>>, pinCells: number[]): Piece[] {
  const root = pinCells[0]!
  const pinsAt = new Map<number, number[]>()
  pinCells.forEach((c, i) => pinsAt.set(c, [...(pinsAt.get(c) ?? []), i]))
  // Depth-first order from the first pin; the tree has no loops because each path stops where it meets the tree.
  const parent = new Map<number, number>([[root, -1]])
  const order: number[] = []
  const stack = [root]
  while (stack.length) {
    const c = stack.pop()!
    order.push(c)
    for (const n of links.get(c) ?? []) if (!parent.has(n)) { parent.set(n, c); stack.push(n) }
  }
  const below = new Map<number, number[]>()
  for (let i = order.length - 1; i >= 0; i--) {
    const c = order[i]!
    const list = [...(pinsAt.get(c) ?? []), ...(below.get(c) ?? [])]
    below.set(c, list)
    const p = parent.get(c)!
    if (p !== -1) below.set(p, [...(below.get(p) ?? []), ...list])
  }
  const pieces: Piece[] = []
  const done = new Set<string>()
  for (const c of order) {
    for (const n0 of links.get(c) ?? []) {
      if (parent.get(n0) !== c || done.has(pairKey(c, n0))) continue
      // Follow the straight run while nothing joins or bends.
      const step = n0 - c
      let end = n0
      done.add(pairKey(c, n0))
      while (!pinsAt.has(end) && links.get(end)!.size === 2) {
        const next = end + step
        if (!links.get(end)!.has(next)) break
        done.add(pairKey(end, next))
        end = next
      }
      pieces.push({ a: board.point(c), b: board.point(end), far: below.get(n0)! })
    }
  }
  return pieces
}

/** Positions for components without a hint: rows below the placed ones, until automatic layout has run. */
export function layoutCircuit(circuit: Circuit, auto?: Map<string, Pt>): Layout {
  let loose = 0
  const hinted = circuit.components.filter((c) => c.position)
  const floor = hinted.length ? Math.max(...hinted.map((c) => c.position!.y)) * GRID * 2 + 140 : 0
  const placed = circuit.components.map((c) => {
    if (c.position) return place(c)
    const at = auto?.get(c.ref) ?? { x: (loose % 6) * 220, y: floor + Math.floor(loose / 6) * 180 }
    loose++
    return place(c, at)
  })
  const byRef = new Map(placed.map((p) => [p.c.ref, p]))
  const pad = 60
  const x0 = snap((placed.length ? Math.min(...placed.map((p) => p.box.x0)) : 0) - pad)
  const y0 = snap((placed.length ? Math.min(...placed.map((p) => p.box.y0)) : 0) - pad)
  const x1 = snap(Math.max(x0 + 200, ...placed.map((p) => p.box.x1 + (labelBeside(p) ? 60 : 0))) + pad)
  const y1 = snap(Math.max(y0 + 120, ...placed.map((p) => p.box.y1)) + pad)
  const board = new Board(x0, y0, x1, y1)
  for (const p of placed) {
    for (let y = Math.ceil(p.box.y0 / GRID) * GRID; y <= p.box.y1; y += GRID) {
      for (let x = Math.ceil(p.box.x0 / GRID) * GRID; x <= p.box.x1; x += GRID) board.blocked[board.cell({ x, y })] = 1
    }
  }
  // Prefer routes that don't run through a component's name.
  for (const p of placed) {
    const [lx0, lx1, ly0, ly1] = labelBeside(p) ? [p.box.x1 + 1, p.box.x1 + 70, p.y - 14, p.y + 14] : [p.x - 45, p.x + 45, p.box.y0 - 32, p.box.y0 - 1]
    for (let y = Math.ceil(ly0 / GRID) * GRID; y <= ly1; y += GRID) for (let x = Math.ceil(lx0 / GRID) * GRID; x <= lx1; x += GRID) board.costly[board.cell({ x, y })] = 1
  }
  // A pin cell belongs to its own net, so other wires keep off it.
  for (const p of placed) for (const pin of p.pins) board.blocked[board.cell(pin)] = 1

  const nets = circuit.nets.map((net, id) => {
    const pins = net.pins.flatMap((r) => {
      const pin = byRef.get(r.ref)?.pins.find((q) => q.id === r.pin)
      return pin ? [{ ref: r.ref, pin: r.pin, x: pin.x, y: pin.y, dir: pin.dir }] : []
    })
    return { net, id, pins, ground: isGround(net) }
  })
  // A wire through a ground symbol would read as a short circuit.
  const reserved = new Set(placed.flatMap((p) => p.pins.map((q) => board.cell(q))))
  for (const n of nets) {
    if (!n.ground) continue
    for (const p of n.pins) {
      for (let k = 1; k <= 3; k++) {
        const at = { x: p.x + p.dir.x * k * GRID, y: p.y + p.dir.y * k * GRID }
        if (at.x < x0 || at.y < y0 || at.x > x1 || at.y > y1) continue
        const cell = board.cell(at)
        if (!reserved.has(cell)) board.blocked[cell] = 1
      }
    }
  }
  const span = (pins: Pt[]): number => pins.reduce((a, p) => a + dist(p, pins[0]!), 0)
  const routed = new Map<number, Piece[]>()
  for (const n of [...nets].sort((a, b) => span(a.pins) - span(b.pins))) {
    if (!n.pins.length) routed.set(n.id, [])
    else if (n.ground) {
      // Ground is drawn as a symbol at each pin, as on a normal schematic.
      routed.set(n.id, n.pins.map((p, i) => ({ a: { x: p.x + p.dir.x * 20, y: p.y + p.dir.y * 20 }, b: { x: p.x, y: p.y }, far: [i] })))
    } else routed.set(n.id, hinted.length === circuit.components.length && n.net.route.length
      ? fromHint(n.net, n.pins) ?? routeNet(board, n.pins, n.id) : routeNet(board, n.pins, n.id))
  }
  const labels = placeLabels(nets.filter((n) => !n.ground).map((n) => ({ name: n.net.name, pieces: routed.get(n.id)! })), placed)
  return {
    placed, byRef, bounds: { x: x0, y: y0, w: x1 - x0, h: y1 - y0 },
    routes: nets.map((n) => ({ net: n.net, pins: n.pins, ground: n.ground, pieces: routed.get(n.id)!, label: labels.get(n.net.name) ?? null })),
  }
}

type Rect = [x0: number, y0: number, x1: number, y1: number]
const hits = (a: Rect, b: Rect): boolean => a[0] < b[2] && a[2] > b[0] && a[1] < b[3] && a[3] > b[1]

/** Net names go along a horizontal piece where they cover no symbol and no other name, and cross the fewest wires. */
function placeLabels(nets: { name: string; pieces: Piece[] }[], placed: Placed[]): Map<string, Pt> {
  const solid: Rect[] = placed.flatMap((p): Rect[] => [
    [p.box.x0, p.box.y0, p.box.x1, p.box.y1],
    labelBeside(p) ? [p.box.x1, p.y - 16, p.box.x1 + 70, p.y + 14] : [p.x - 34, p.box.y0 - 34, p.x + 34, p.box.y0 - 2],
  ])
  const wires = nets.flatMap((n) => n.pieces.map((p) => ({
    net: n.name, r: [Math.min(p.a.x, p.b.x) - 1, Math.min(p.a.y, p.b.y) - 1, Math.max(p.a.x, p.b.x) + 1, Math.max(p.a.y, p.b.y) + 1] as Rect,
  })))
  const out = new Map<string, Pt>()
  for (const n of nets) {
    const half = n.name.length * 3.6 + 3
    let best: { at: Pt; r: Rect; cost: number } | null = null
    for (const p of n.pieces) {
      const len = Math.abs(p.a.x - p.b.x)
      if (p.a.y !== p.b.y || len < half * 1.5) continue
      const x0 = Math.min(p.a.x, p.b.x)
      for (const share of [0.5, 0.3, 0.7]) {
        for (const y of [p.a.y - 6, p.a.y + 14]) {
          const x = x0 + len * share
          const r: Rect = [x - half, y - 9, x + half, y + 2]
          if (solid.some((s) => hits(r, s))) continue
          const cost = wires.filter((w) => w.net !== n.name && hits(r, w.r)).length * 100 + (y > p.a.y ? 30 : 0) + Math.abs(share - 0.5) * 20 - Math.min(len, 200) / 10
          if (!best || cost < best.cost) best = { at: { x, y }, r, cost }
        }
      }
    }
    if (best) { out.set(n.name, best.at); solid.push(best.r) }
  }
  return out
}

/**
 * Uses the backend's polylines only if they really end on our pins; its symbols may be sized differently, and a wire
 * that stops short of its pin would be wrong.
 */
function fromHint(net: Net, pins: NetPinAt[]): Piece[] | null {
  const ends = new Set(net.route.flatMap((l) => l.map((p) => `${snap(p.x * GRID * 2)},${snap(p.y * GRID * 2)}`)))
  if (!pins.every((p) => ends.has(`${p.x},${p.y}`))) return null
  const all = net.route.flat().map((p) => ({ x: snap(p.x * GRID * 2), y: snap(p.y * GRID * 2) }))
  const xs = all.map((p) => p.x)
  const ys = all.map((p) => p.y)
  const board = new Board(Math.min(...xs), Math.min(...ys), Math.max(...xs), Math.max(...ys))
  const links = new Map<number, Set<number>>()
  for (const line of net.route) {
    for (let i = 1; i < line.length; i++) {
      let a = board.cell({ x: snap(line[i - 1]!.x * GRID * 2), y: snap(line[i - 1]!.y * GRID * 2) })
      const b = board.cell({ x: snap(line[i]!.x * GRID * 2), y: snap(line[i]!.y * GRID * 2) })
      const step = a % board.cols === b % board.cols ? board.cols * Math.sign(b - a) : Math.sign(b - a)
      if (step === 0 || (b - a) % step) { if (a === b) continue; return null }
      while (a !== b) {
        const n = a + step
        ;(links.get(a) ?? links.set(a, new Set()).get(a)!).add(n)
        ;(links.get(n) ?? links.set(n, new Set()).get(n)!).add(a)
        a = n
      }
    }
  }
  const edges = [...links.values()].reduce((s, v) => s + v.size, 0) / 2
  if (edges !== links.size - 1) return null // loops or gaps: per-piece current would be undefined
  return toPieces(board, links, pins.map((p) => board.cell(p)))
}

// --- Currents --------------------------------------------------------------------------------------

export interface Term { channel: string; sign: 1 | -1 }

/** The channel that gives the current into a pin, or null if the run doesn't carry it. */
export function pinTerm(c: ComponentInstance, pin: string, has: (ch: string) => boolean): Term | null {
  const own = `I(${c.ref}.${pin})`
  if (has(own)) return { channel: own, sign: 1 }
  const part = `I(${c.ref})`
  const i = c.pins.findIndex((p) => p.id === pin)
  if (!has(part) || i < 0) return null
  if (i === 0) return { channel: part, sign: 1 }
  return c.pins.length === 2 ? { channel: part, sign: -1 } : null
}

/**
 * Current from `a` to `b` in a piece, as a sum of channels. When one pin on the far side has no data, the near side
 * is used instead (Kirchhoff's current law). Null means the run can't tell, and the wire is drawn without flow.
 */
export function pieceTerms(route: Route, piece: Piece, byRef: Map<string, Placed>, has: (ch: string) => boolean): Term[] | null {
  const terms = route.pins.map((p) => { const c = byRef.get(p.ref)?.c; return c ? pinTerm(c, p.pin, has) : null })
  const sum = (ids: number[], flip: 1 | -1): Term[] | null => {
    const out: Term[] = []
    for (const i of ids) {
      const t = terms[i]
      if (!t) return null
      out.push({ channel: t.channel, sign: (t.sign * flip) as 1 | -1 })
    }
    return out
  }
  const far = new Set(piece.far)
  return sum(piece.far, 1) ?? (route.ground ? null : sum(route.pins.map((_, i) => i).filter((i) => !far.has(i)), -1))
}

/** Automatic placement with ELK, for circuits without position hints. Loaded only when needed. */
export async function autoPlace(circuit: Circuit): Promise<Map<string, Pt>> {
  const { default: Elk } = await import('elkjs/lib/elk.bundled.js')
  const placed = circuit.components.map((c) => place({ ...c, position: null }))
  const byRef = new Map(placed.map((p) => [p.c.ref, p]))
  const port = (ref: string, pin: string) => `${ref}\u0000${pin}`
  const res = await new Elk().layout({
    id: 'root',
    layoutOptions: {
      'elk.algorithm': 'layered', 'elk.direction': 'RIGHT', 'elk.spacing.nodeNode': '60',
      'elk.layered.spacing.nodeNodeBetweenLayers': '110', 'elk.edgeRouting': 'ORTHOGONAL',
    },
    children: placed.map((p) => ({
      id: p.c.ref, width: p.w + 20, height: p.h + 20, layoutOptions: { 'elk.portConstraints': 'FIXED_POS' },
      ports: p.pins.map((q) => ({ id: port(p.c.ref, q.id), x: q.x + p.w / 2 + 10, y: q.y + p.h / 2 + 10, width: 0, height: 0 })),
    })),
    edges: circuit.nets.filter((n) => !isGround(n)).flatMap((n) => {
      const pins = n.pins.filter((p) => byRef.get(p.ref)?.pins.some((q) => q.id === p.pin))
      return pins.slice(1).map((p, i) => ({
        id: `${n.name}#${i}`, sources: [port(pins[0]!.ref, pins[0]!.pin)], targets: [port(p.ref, p.pin)],
      }))
    }),
  })
  return new Map((res.children ?? []).map((n) => [n.id, { x: snap((n.x ?? 0) + (n.width ?? 0) / 2), y: snap((n.y ?? 0) + (n.height ?? 0) / 2) }]))
}
