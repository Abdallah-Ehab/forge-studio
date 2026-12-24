// Draws a running circuit: wires coloured by voltage, moving current dots, and glow for power.
import { voltColor } from './colors'
import type { RunFrames } from './frames'
import { pieceTerms, pinTerm, type Layout, type Piece } from './graph'

export const DOT_GAP = 18
/** Dot speed in schematic pixels per second when |I| equals the full-scale current. */
export const DOT_SPEED = 150

export interface FlowOptions {
  fullScale: number; range: [number, number]; power: number
  /** Only these parts glow from their power. Without it, every part does. */
  hot?: ReadonlySet<string>
}
/** An indicator LED is at full brightness with this current, in A. */
const LED_FULL = 0.02

interface PieceFlow {
  piece: Piece; len: number; ux: number; uy: number
  /** Distance from the net's first pin, so dots stay evenly spaced around corners and through junctions. */
  start: number
  chans: { ch: number; sign: number }[] | null
  phase: number
}
interface NetFlow { volt: number | undefined; pieces: PieceFlow[] }
type Light = 'red' | 'green' | 'yellow' | 'blue' | 'white'
/** The colour is part of the part's name. */
const COLOURS: [RegExp, Light][] = [[/wp7113gd/i, 'green'], [/wp7113yd/i, 'yellow'], [/wp7113qbc/i, 'blue'], [/wp7113qwc|white/i, 'white']]
const lightOf = (id: string): Light => COLOURS.find(([name]) => name.test(id))?.[1] ?? 'red'
interface PartPower { ref: string; led: Light | null; x: number; y: number; r: number; pins: { v: number; i: number; sign: number }[] }

/** Signed dot velocity in px/s: direction from the sign, speed proportional to |I|, capped at full scale. */
export function dotVelocity(current: number, fullScale: number): number {
  if (!Number.isFinite(current) || fullScale <= 0) return 0
  return Math.max(-1, Math.min(1, current / fullScale)) * DOT_SPEED
}

export class FlowModel {
  readonly nets: NetFlow[]
  readonly parts: PartPower[]
  /** Wire pieces the run has no current data for. */
  readonly unknown: number

  constructor(readonly layout: Layout, readonly run: RunFrames) {
    const has = (ch: string) => run.index.has(ch)
    let unknown = 0
    this.nets = layout.routes.map((r) => {
      const at = new Map<string, number>()
      const key = (p: { x: number; y: number }) => `${p.x},${p.y}`
      return {
        volt: run.index.get(`V(${r.net.name})`),
        pieces: r.pieces.map((piece) => {
          const dx = piece.b.x - piece.a.x
          const dy = piece.b.y - piece.a.y
          const len = Math.hypot(dx, dy) || 1
          const start = at.get(key(piece.a)) ?? 0
          at.set(key(piece.b), start + len)
          const terms = pieceTerms(r, piece, layout.byRef, has)
          if (!terms) unknown++
          return { piece, len, ux: dx / len, uy: dy / len, start, phase: 0, chans: terms && terms.map((t) => ({ ch: run.index.get(t.channel)!, sign: t.sign })) }
        }),
      }
    })
    this.unknown = unknown
    const netOf = new Map<string, string>()
    for (const r of layout.routes) for (const p of r.pins) netOf.set(`${p.ref}\n${p.pin}`, r.net.name)
    this.parts = layout.placed.flatMap((p) => {
      const pins = p.pins.flatMap((q) => {
        const net = netOf.get(`${p.c.ref}\n${q.id}`)
        if (!net) return []
        const t = pinTerm(p.c, q.id, has)
        const v = run.index.get(`V(${net})`)
        return [t && v !== undefined ? { v, i: run.index.get(t.channel)!, sign: t.sign as number } : null]
      })
      if (!pins.length || pins.some((q) => q === null)) return []
      return [{ ref: p.c.ref, led: p.kind === 'led' ? lightOf(p.c.component_id) : null, x: p.x, y: p.y, r: Math.max(p.box.x1 - p.box.x0, p.box.y1 - p.box.y0) * 0.75 + 14, pins: pins as PartPower['pins'] }]
    })
  }

  current(p: PieceFlow, t: number): number {
    if (!p.chans) return NaN
    let i = 0
    for (const c of p.chans) i += c.sign * this.run.at(c.ch, t)
    return i
  }

  power(p: PartPower, t: number): number {
    let w = 0
    for (const q of p.pins) w += this.run.at(q.v, t) * this.run.at(q.i, t) * q.sign
    return w
  }

  /** Largest power any part takes over the run, for the glow scale. */
  peakPower(): number {
    let max = 0
    const step = Math.max(1, Math.floor(this.run.count / 120))
    for (let i = 0; i < this.run.count; i += step) for (const p of this.parts) max = Math.max(max, this.power(p, i * this.run.dt))
    return max
  }

  draw(ctx: CanvasRenderingContext2D, t: number, wallDt: number, o: FlowOptions, view: { x0: number; y0: number; x1: number; y1: number }, sprites: Sprites): void {
    ctx.globalCompositeOperation = 'lighter'
    for (const p of this.parts) {
      if (p.led) { // an LED shows its light instead of its heat
        const i = Math.max(...p.pins.map((q) => this.run.at(q.i, t) * q.sign))
        const light = Math.sqrt(Math.min(1, Math.max(0, i) / LED_FULL))
        if (light < 0.02) continue
        ctx.globalAlpha = light
        ctx.drawImage(sprites.light[p.led], p.x - p.r * 1.4, p.y - p.r * 1.4, p.r * 2.8, p.r * 2.8)
        continue
      }
      const w = this.power(p, t)
      if (!(w > 0) || o.power <= 0 || (o.hot && !o.hot.has(p.ref))) continue
      ctx.globalAlpha = Math.min(1, Math.sqrt(w / o.power)) * 0.85
      ctx.drawImage(sprites.heat, p.x - p.r, p.y - p.r, p.r * 2, p.r * 2)
    }
    ctx.globalAlpha = 1
    ctx.globalCompositeOperation = 'source-over'
    ctx.lineCap = 'round'
    ctx.lineWidth = 3.2
    for (const n of this.nets) {
      ctx.strokeStyle = voltColor(this.run.at(n.volt, t), o.range[0], o.range[1])
      ctx.beginPath()
      for (const { piece } of n.pieces) { ctx.moveTo(piece.a.x, piece.a.y); ctx.lineTo(piece.b.x, piece.b.y) }
      ctx.stroke()
    }
    const min = o.fullScale * 0.004
    for (const n of this.nets) {
      for (const p of n.pieces) {
        const i = this.current(p, t)
        if (!(Math.abs(i) > min)) continue
        p.phase = (p.phase + dotVelocity(i, o.fullScale) * wallDt) % DOT_GAP
        const { a, b } = p.piece
        if (Math.max(a.x, b.x) < view.x0 || Math.min(a.x, b.x) > view.x1 || Math.max(a.y, b.y) < view.y0 || Math.min(a.y, b.y) > view.y1) continue
        const r = 3.4 + 2.2 * Math.min(1, Math.abs(i) / o.fullScale)
        for (let s = (((p.phase - p.start) % DOT_GAP) + DOT_GAP) % DOT_GAP; s < p.len; s += DOT_GAP) {
          ctx.drawImage(sprites.dot, a.x + p.ux * s - r, a.y + p.uy * s - r, r * 2, r * 2)
        }
      }
    }
  }
}

/** Bitmaps, because drawing from a canvas takes a snapshot of it for every one of the thousand dots. */
export interface Sprites { dot: ImageBitmap; heat: ImageBitmap; light: Record<Light, ImageBitmap> }
export function makeSprites(): Sprites {
  const radial = (stops: [number, string][]): ImageBitmap => {
    const c = new OffscreenCanvas(64, 64)
    const x = c.getContext('2d')!
    const g = x.createRadialGradient(32, 32, 0, 32, 32, 32)
    for (const [at, col] of stops) g.addColorStop(at, col)
    x.fillStyle = g
    x.fillRect(0, 0, 64, 64)
    return c.transferToImageBitmap()
  }
  return {
    dot: radial([[0, 'rgba(255,244,200,1)'], [0.42, 'rgba(240,207,86,1)'], [0.55, 'rgba(240,207,86,.35)'], [1, 'rgba(240,207,86,0)']]),
    light: {
      red: radial([[0, 'rgba(255,235,225,1)'], [0.12, 'rgba(255,90,70,.95)'], [0.35, 'rgba(255,45,40,.45)'], [1, 'rgba(255,30,30,0)']]),
      green: radial([[0, 'rgba(235,255,230,1)'], [0.12, 'rgba(120,255,90,.95)'], [0.35, 'rgba(60,220,60,.45)'], [1, 'rgba(30,200,40,0)']]),
      yellow: radial([[0, 'rgba(255,250,225,1)'], [0.12, 'rgba(255,215,60,.95)'], [0.35, 'rgba(255,190,20,.45)'], [1, 'rgba(255,170,0,0)']]),
      blue: radial([[0, 'rgba(230,240,255,1)'], [0.12, 'rgba(80,140,255,.95)'], [0.35, 'rgba(50,90,255,.5)'], [1, 'rgba(30,60,255,0)']]),
      white: radial([[0, 'rgba(255,255,255,1)'], [0.12, 'rgba(240,246,255,.95)'], [0.35, 'rgba(215,230,255,.42)'], [1, 'rgba(200,220,255,0)']]),
    },
    heat: radial([[0, 'rgba(255,140,60,.75)'], [0.45, 'rgba(255,120,50,.35)'], [1, 'rgba(255,110,40,0)']]),
  }
}
