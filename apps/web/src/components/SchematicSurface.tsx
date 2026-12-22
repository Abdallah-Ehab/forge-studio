import { useCallback, useEffect, useMemo, useRef, useState, type PointerEvent } from 'react'
import { voltColor } from '@/lib/colors'
import type { RunFrames } from '@/lib/frames'
import { FlowModel, makeSprites, type FlowOptions } from '@/lib/flow'
import { autoPlace, layoutCircuit, type Layout, type Pt, type Route } from '@/lib/graph'
import type { Playback } from '@/state/playback'
import type { Selection } from '@/state/ui'
import type { Circuit, SimCheck } from '@/types/forge'
import { SchematicSymbol } from './SchematicSymbol'
import { Icon, useResize } from './ui'

export interface SimLayer {
  run: RunFrames; version: number; playback: Playback; options: FlowOptions; checks: SimCheck[]
}
interface Props {
  circuit: Circuit
  selection: Selection | null
  onSelect: (s: Selection | null, piece?: { route: Route; index: number }) => void
  fresh?: Record<string, number>
  sim?: SimLayer
  /** Parts that a click operates, such as switches. */
  operable?: ReadonlySet<string>
}

const FRESH_MS = 4000
const noChecks: SimCheck[] = []

/** Positions come from the circuit's layout hints; without hints, ELK places the parts. */
function useLayout(circuit: Circuit): Layout {
  const [auto, setAuto] = useState<Map<string, Pt>>()
  const needsAuto = circuit.components.some((c) => !c.position)
  useEffect(() => {
    if (!needsAuto) return
    let stale = false
    // Wait for a pause in edits rather than rearranging on every new part.
    const timer = setTimeout(() => {
      autoPlace(circuit).then((m) => { if (!stale) setAuto(m) }, (e: unknown) => console.error('Automatic layout failed', e))
    }, 250)
    return () => { stale = true; clearTimeout(timer) }
  }, [circuit, needsAuto])
  return useMemo(() => layoutCircuit(circuit, auto), [circuit, auto])
}

export function SchematicSurface({ circuit, selection, onSelect, fresh, sim, operable }: Props) {
  const layout = useLayout(circuit)
  const group = useRef<SVGGElement>(null)
  const canvas = useRef<HTMLCanvasElement>(null)
  const svg = useRef<SVGSVGElement>(null)
  const view = useRef({ x: 0, y: 0, k: 1, touched: false })
  const size = useRef({ w: 0, h: 0 })
  const model = useMemo(() => (sim ? new FlowModel(layout, sim.run) : null), [layout, sim?.run]) // eslint-disable-line
  const paint = useRef<(t: number, dt: number) => void>(() => {})

  const apply = useCallback(() => {
    const v = view.current
    group.current?.setAttribute('transform', `translate(${v.x} ${v.y}) scale(${v.k})`)
    paint.current(sim?.playback.t ?? 0, 0)
  }, [sim?.playback])

  const fit = useCallback(() => {
    const { w, h } = size.current
    if (!w || !h) return
    const b = layout.bounds
    const k = Math.min(1.6, w / b.w, h / b.h)
    view.current = { k, x: w / 2 - (b.x + b.w / 2) * k, y: h / 2 - (b.y + b.h / 2) * k, touched: false }
    apply()
  }, [layout, apply])

  const root = useResize((w, h) => {
    size.current = { w, h }
    // In pixels, because with a percentage size Chromium lays out all of the SVG's text again on every frame in which
    // anything else on the page changes, such as the time readout. With 300 parts that took 40 ms.
    svg.current?.setAttribute('width', String(w))
    svg.current?.setAttribute('height', String(h))
    const c = canvas.current
    if (c) { c.width = w * devicePixelRatio; c.height = h * devicePixelRatio }
    if (view.current.touched) apply()
    else fit()
  })
  useEffect(() => { if (view.current.touched) apply(); else fit() }, [fit, apply])

  const opts = sim?.options
  const playback = sim?.playback
  useEffect(() => {
    if (!model || !opts || !playback) return
    const ctx = canvas.current!.getContext('2d')!
    const sprites = makeSprites()
    paint.current = (t, dt) => {
      const { x, y, k } = view.current
      const { w, h } = size.current
      const d = devicePixelRatio
      ctx.setTransform(1, 0, 0, 1, 0, 0)
      ctx.clearRect(0, 0, w * d, h * d)
      ctx.setTransform(k * d, 0, 0, k * d, x * d, y * d)
      model.draw(ctx, t, dt, opts, { x0: -x / k, y0: -y / k, x1: (w - x) / k, y1: (h - y) / k }, sprites)
    }
    return playback.onTick((t, dt) => paint.current(t, dt))
  }, [model, opts, playback])
  const version = sim?.version
  useEffect(() => { playback?.kick() }, [version, playback])

  // React's wheel listener is passive, so zoom needs its own.
  useEffect(() => {
    const el = root.current!
    const wheel = (e: WheelEvent) => {
      e.preventDefault()
      const r = el.getBoundingClientRect()
      const v = view.current
      const k = Math.min(5, Math.max(0.12, v.k * Math.exp(-e.deltaY * (e.ctrlKey ? 0.01 : 0.0015))))
      const px = e.clientX - r.left
      const py = e.clientY - r.top
      view.current = { k, x: px - ((px - v.x) * k) / v.k, y: py - ((py - v.y) * k) / v.k, touched: true }
      apply()
    }
    el.addEventListener('wheel', wheel, { passive: false })
    return () => el.removeEventListener('wheel', wheel)
  }, [apply, root])

  const drag = useRef<{ x: number; y: number; moved: boolean } | null>(null)
  const down = (e: PointerEvent) => { if (e.button <= 1) drag.current = { x: e.clientX, y: e.clientY, moved: false } }
  const move = (e: PointerEvent) => {
    const d = drag.current
    if (!d) return
    const dx = e.clientX - d.x
    const dy = e.clientY - d.y
    if (!d.moved && Math.hypot(dx, dy) < 4) return
    if (!d.moved) { d.moved = true; e.currentTarget.setPointerCapture(e.pointerId) }
    d.x = e.clientX; d.y = e.clientY
    view.current = { ...view.current, x: view.current.x + dx, y: view.current.y + dy, touched: true }
    apply()
  }
  const up = () => { if (!drag.current?.moved) { drag.current = null; return } setTimeout(() => { drag.current = null }) }

  const select = useCallback((ref: string) => { if (!drag.current?.moved) onSelect({ kind: 'component', id: ref }) }, [onSelect])
  const now = Date.now()
  const isFresh = (key: string) => !!fresh?.[key] && now - fresh[key]! < FRESH_MS
  const checksFor = useMemo(() => {
    const m = new Map<string, SimCheck[]>()
    for (const c of sim?.checks ?? []) for (const r of c.refs) m.set(r, [...(m.get(r) ?? []), c])
    return m
  }, [sim?.checks])

  return (
    <div ref={root} className="graticule relative h-full touch-none overflow-hidden [contain:strict]" onPointerDown={down} onPointerMove={move} onPointerUp={up} onPointerCancel={up}>
      {sim && <canvas ref={canvas} className="pointer-events-none absolute inset-0 size-full" />}
      <svg ref={svg} className="absolute top-0 left-0 will-change-transform" role="group" aria-label="Schematic" onClick={() => { if (!drag.current?.moved) onSelect(null) }}>
        <g ref={group}>
          {layout.routes.map((r) => (
            <Wire key={r.net.name} r={r} sim={!!sim} fresh={isFresh(`net:${r.net.name}`)} selected={selection?.kind === 'net' && selection.id === r.net.name}
              onPick={(index) => { if (!drag.current?.moved) onSelect({ kind: 'net', id: r.net.name }, { route: r, index }) }} />
          ))}
          {layout.placed.map((p) => (
            <SchematicSymbol key={p.c.ref} p={p} selected={selection?.kind === 'component' && selection.id === p.c.ref}
              fresh={isFresh(`ref:${p.c.ref}`)} checks={checksFor.get(p.c.ref) ?? noChecks} operable={operable?.has(p.c.ref)} onSelect={select} />
          ))}
        </g>
      </svg>
      <button className="btn absolute right-3 bottom-3" onClick={fit}><Icon name="fit" />Fit</button>
      {model && model.unknown > 0 && (
        <p className="absolute top-3 right-3 max-w-xs rounded bg-panel px-3 py-1.5 text-sm">
          This run has no current data for {model.unknown} wire {model.unknown === 1 ? 'section' : 'sections'}, so no flow is shown there.
        </p>
      )}
    </div>
  )
}

const REST = voltColor(3, 0, 5)

function Wire({ r, sim, fresh, selected, onPick }: { r: Route; sim: boolean; fresh: boolean; selected: boolean; onPick: (i: number) => void }) {
  return (
    <g data-net={r.net.name} className="cursor-pointer" onClick={(e) => e.stopPropagation()}>
      {r.pieces.map((p, i) => {
        const d = `M${p.a.x} ${p.a.y}L${p.b.x} ${p.b.y}`
        return (
          <g key={`${d}${i}`} onClick={() => onPick(i)}>
            {selected && <path d={d} stroke="#edf0ee" strokeOpacity={0.35} strokeWidth={9} strokeLinecap="round" />}
            {!sim && <path d={d} pathLength={1} stroke={r.ground ? '#96a2a5' : REST} strokeWidth={2} strokeLinecap="round" className={fresh ? 'wire-new' : undefined} style={fresh ? { animationDelay: `${Math.min(i * 0.09, 0.9)}s` } : undefined} />}
            <path d={d} stroke="transparent" strokeWidth={14} />
          </g>
        )
      })}
      {r.ground && r.pieces.map((p, i) => {
        const a = (Math.atan2(p.a.y - p.b.y, p.a.x - p.b.x) * 180) / Math.PI - 90
        return <path key={i} transform={`translate(${p.a.x} ${p.a.y}) rotate(${a})`} d="M-9 0H9M-5.5 4.5H5.5M-2 9H2" stroke="#96a2a5" strokeWidth={1.8} strokeLinecap="round" />
      })}
      {r.label && <text x={r.label.x} y={r.label.y} textAnchor="middle" fontSize={11} fill="#b9c2c3" fontFamily="B612" paintOrder="stroke" stroke="#0d1c21" strokeWidth={4}>{r.net.name}</text>}
    </g>
  )
}
