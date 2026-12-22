import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type PointerEvent } from 'react'
import { voltColor } from '@/lib/colors'
import type { RunFrames } from '@/lib/frames'
import { FlowModel, makeSprites, type FlowOptions } from '@/lib/flow'
import { autoPlace, layoutCircuit, type Layout, type Pt, type Route } from '@/lib/graph'
import { buildTimes, useEffects } from '@/lib/effects'
import type { Playback } from '@/state/playback'
import type { Selection } from '@/state/ui'
import { wireTarget } from '@/lib/bench'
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
  /** Draw the whole circuit from nothing, because it's new to the user. */
  intro?: boolean
  sim?: SimLayer
  /** Parts that a click operates, such as switches. */
  operable?: ReadonlySet<string>
  editing?: Editing
}

/** What the user can do to the drawing. Without it, the drawing is only for looking. */
export interface Editing {
  onMove: (ref: string, at: Pt) => void
  /** When set, a click on a pin or wire picks it instead of selecting. */
  onPick?: (pin: string) => void
  onConnect: (a: string, b: string) => void
  /** A part from the library was dropped here. */
  onDrop: (partId: string, at: Pt) => void
  /** Filled in by the surface: the drawing's coordinates in the middle of the view, and the layout. */
  surface: { current: { centre: () => Pt; layout: Layout } | null }
  cutting: number | null
}
export const PART_MIME = 'application/x-forge-part'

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

export function SchematicSurface({ circuit, selection, onSelect, fresh, intro = false, sim, operable, editing }: Props) {
  const [held, setHeld] = useState<{ ref: string; at: Pt } | null>(null)
  // While a part is dragged, the drawing already shows it in its new place, with its wires.
  const shown = useMemo(() => (held ? { ...circuit, components: circuit.components.map((c) => (c.ref === held.ref ? { ...c, position: { rotation: 0 as const, mirrored: false, ...c.position, x: held.at.x / 20, y: held.at.y / 20 } } : c)) } : circuit), [circuit, held])
  useEffect(() => setHeld(null), [circuit])
  const layout = useLayout(shown)
  const [wire, setWire] = useState<{ from: string; start: Pt; to: Pt; hit: boolean } | null>(null)
  const canEdit = !!editing
  const effects = useEffects()
  /** Parts and wires that are drawing themselves now. */
  const [build, setBuild] = useState<ReturnType<typeof buildTimes> | null>(null)
  // Every arrival is drawn once. Before the browser paints, or it would show for a moment in full.
  const drawn = useRef(new Map<string, number>())
  const introduced = useRef(false)
  useLayoutEffect(() => {
    const now = Date.now()
    const whole = intro && !introduced.current
    if (intro && layout.placed.length) introduced.current = true
    const isNew = (key: string) => {
      const at = fresh?.[key]
      const old = drawn.current.get(key) === (at ?? 0)
      drawn.current.set(key, at ?? 0)
      return whole || (!!at && !old && now - at < FRESH_MS)
    }
    const parts = layout.placed.filter((p) => isNew(`ref:${p.c.ref}`))
    const nets = layout.routes.filter((r) => isNew(`net:${r.net.name}`))
    if (effects === 'none' || !(parts.length || nets.length)) return
    const next = buildTimes(parts.map((p) => ({ ref: p.c.ref, x: p.x, y: p.y })), nets.map((r) => ({ name: r.net.name, refs: r.pins.map((p) => p.ref) })))
    // What is still being drawn keeps its time, so that it doesn't start again.
    setBuild((old) => ({ parts: new Map([...next.parts, ...(old?.parts ?? [])]), nets: new Map([...next.nets, ...(old?.nets ?? [])]), total: next.total }))
  }, [fresh, circuit, intro]) // eslint-disable-line
  useEffect(() => {
    if (!build) return
    const timer = setTimeout(() => setBuild(null), build.total * 1000)
    return () => clearTimeout(timer)
  }, [build])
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
    const k = Math.min(canEdit ? 1.25 : 1.6, w / b.w, h / b.h)
    view.current = { k, x: w / 2 - (b.x + b.w / 2) * k, y: h / 2 - (b.y + b.h / 2) * k, touched: false }
    apply()
  }, [layout, apply, canEdit])

  const root = useResize((w, h) => {
    const before = size.current
    if (view.current.touched && before.w) { view.current.x += (w - before.w) / 2; view.current.y += (h - before.h) / 2 } // keep the middle in the middle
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
  // While someone edits, the view stays put. It only adjusts to the first part, and to a new size of the pane.
  const fitted = useRef(false)
  useEffect(() => {
    if (view.current.touched || (canEdit && fitted.current)) apply()
    else fit()
    fitted.current = circuit.components.length > 0
  }, [fit, apply]) // eslint-disable-line

  const opts = sim?.options
  const playback = sim?.playback
  useEffect(() => {
    if (!model || !opts || !playback) return
    // This canvas comes and goes with the run, and then no resize tells it its size.
    const c = canvas.current!
    const [cw, ch] = [size.current.w * devicePixelRatio, size.current.h * devicePixelRatio]
    if (c.width !== Math.floor(cw) || c.height !== Math.floor(ch)) { c.width = cw; c.height = ch }
    const ctx = c.getContext('2d')!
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

  const toDrawing = (e: { clientX: number; clientY: number }): Pt => {
    const r = root.current!.getBoundingClientRect()
    const { x, y, k } = view.current
    return { x: (e.clientX - r.left - x) / k, y: (e.clientY - r.top - y) / k }
  }
  useEffect(() => {
    if (!editing) return
    editing.surface.current = { layout, centre: () => { const { x, y, k } = view.current; return { x: (size.current.w / 2 - x) / k, y: (size.current.h / 2 - y) / k } } }
  })
  const part = useRef<{ ref: string; from: Pt; origin: Pt } | null>(null)

  const drag = useRef<{ x: number; y: number; moved: boolean } | null>(null)
  const down = (e: PointerEvent) => {
    if (e.button > 1) return
    setBuild(null) // whoever works doesn't want to wait
    drag.current = { x: e.clientX, y: e.clientY, moved: false }
    part.current = null
    if (!editing || e.button) return
    const el = e.target as Element
    if (editing.onPick) {
      const target = wireTarget(layout, toDrawing(e), '', 20)
      if (target) { drag.current.moved = true; editing.onPick(target.pin); return }
    }
    const pin = el.closest('[data-pin]')?.getAttribute('data-pin')
    if (pin) {
      const [ref, id] = [pin.slice(0, pin.indexOf('.')), pin.slice(pin.indexOf('.') + 1)]
      const at = layout.byRef.get(ref)!.pins.find((q) => q.id === id)!
      drag.current.moved = true // so that nothing gets selected
      e.currentTarget.setPointerCapture(e.pointerId)
      setWire({ from: pin, start: at, to: at, hit: false })
      return
    }
    const p = layout.byRef.get(el.closest('[data-ref]')?.getAttribute('data-ref') ?? '')
    if (p) part.current = { ref: p.c.ref, from: toDrawing(e), origin: p }
  }
  const move = (e: PointerEvent) => {
    const d = drag.current
    if (!d) return
    if (wire) {
      const at = toDrawing(e)
      const target = wireTarget(layout, at, wire.from)
      setWire({ ...wire, to: target?.at ?? at, hit: !!target })
      return
    }
    const dx = e.clientX - d.x
    const dy = e.clientY - d.y
    if (!d.moved && Math.hypot(dx, dy) < 4) return
    if (!d.moved) { d.moved = true; e.currentTarget.setPointerCapture(e.pointerId) }
    if (part.current) {
      const at = toDrawing(e)
      const { ref, from, origin } = part.current
      const next = { x: Math.round((origin.x + at.x - from.x) / 10) * 10, y: Math.round((origin.y + at.y - from.y) / 10) * 10 }
      if (!held || held.at.x !== next.x || held.at.y !== next.y) setHeld({ ref, at: next })
      return
    }
    d.x = e.clientX; d.y = e.clientY
    view.current = { ...view.current, x: view.current.x + dx, y: view.current.y + dy, touched: true }
    apply()
  }
  const up = (e: PointerEvent) => {
    if (wire) {
      const target = wireTarget(layout, toDrawing(e), wire.from)
      setWire(null)
      if (target && e.type !== 'pointercancel') editing?.onConnect(wire.from, target.pin)
    }
    if (part.current && held) {
      if (e.type === 'pointercancel') setHeld(null)
      else editing?.onMove(held.ref, held.at)
    }
    part.current = null
    if (!drag.current?.moved) { drag.current = null; return } setTimeout(() => { drag.current = null })
  }

  const select = useCallback((ref: string) => { if (!drag.current?.moved) onSelect({ kind: 'component', id: ref }) }, [onSelect])
  const now = Date.now()
  const isFresh = (key: string) => !!fresh?.[key] && now - fresh[key]! < FRESH_MS
  const checksFor = useMemo(() => {
    const m = new Map<string, SimCheck[]>()
    for (const c of sim?.checks ?? []) for (const r of c.refs) m.set(r, [...(m.get(r) ?? []), c])
    return m
  }, [sim?.checks])

  return (
    <div ref={root} className="graticule relative h-full touch-none overflow-hidden [contain:strict]" data-building={!!build} onPointerDown={down} onPointerMove={move} onPointerUp={up} onPointerCancel={up}
      onDragOver={editing && ((e) => { if (e.dataTransfer.types.includes(PART_MIME)) { e.preventDefault(); e.dataTransfer.dropEffect = 'copy' } })}
      onDrop={editing && ((e) => { const id = e.dataTransfer.getData(PART_MIME); if (id) { e.preventDefault(); editing.onDrop(id, toDrawing(e)) } })}>
      {sim && <canvas ref={canvas} className={`pointer-events-none absolute inset-0 size-full ${build ? 'opacity-0' : 'opacity-100 transition-opacity duration-500'}`} />}
      <svg ref={svg} className="absolute top-0 left-0 will-change-transform" role="group" aria-label="Schematic" onClick={() => { if (!drag.current?.moved) onSelect(null) }}>
        <g ref={group}>
          {layout.routes.map((r) => (
            <Wire key={r.net.name} r={r} sim={!!sim && !build} delay={build?.nets.get(r.net.name)} selected={selection?.kind === 'net' && selection.id === r.net.name} cutting={selection?.kind === 'net' && selection.id === r.net.name ? (editing?.cutting ?? null) : null}
              onPick={(index) => { if (!drag.current?.moved) onSelect({ kind: 'net', id: r.net.name }, { route: r, index }) }} />
          ))}
          {layout.placed.map((p) => (
            <SchematicSymbol key={p.c.ref} p={p} selected={selection?.kind === 'component' && selection.id === p.c.ref}
              fresh={isFresh(`ref:${p.c.ref}`)} checks={checksFor.get(p.c.ref) ?? noChecks} operable={operable?.has(p.c.ref)} delay={build?.parts.get(p.c.ref)} onSelect={select} />
          ))}
          {editing && !build && layout.placed.flatMap((p) => p.pins.map((q) => {
            const on = circuit.nets.some((n) => n.pins.some((x) => x.ref === p.c.ref && x.pin === q.id))
            return (
              <g key={`${p.c.ref}.${q.id}`} data-pin={`${p.c.ref}.${q.id}`} className="group cursor-crosshair">
                <title>{`${p.c.ref} ${q.name}${editing.onPick ? ': click to ground' : ': drag to connect'}`}</title>
                <circle cx={q.x} cy={q.y} r={8} fill="transparent" />
                <circle cx={q.x} cy={q.y} r={on ? 3 : 4} fill={on ? '#c4f0ff' : '#061018'} stroke={on ? 'none' : '#f0cf56'} strokeWidth={1.6} className="pointer-events-none" />
                <circle cx={q.x} cy={q.y} r={8} fill="none" stroke="#4cc3e6" strokeWidth={2} className="pointer-events-none opacity-0 group-hover:opacity-100" />
              </g>
            )
          }))}
          {wire && <g className="pointer-events-none"><path d={`M${wire.start.x} ${wire.start.y}L${wire.to.x} ${wire.to.y}`} stroke="#4cc3e6" strokeWidth={2.5} strokeDasharray={wire.hit ? undefined : '6 5'} strokeLinecap="round" />{wire.hit && <circle cx={wire.to.x} cy={wire.to.y} r={9} fill="none" stroke="#4cc3e6" strokeWidth={2.5} />}</g>}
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

function Wire({ r, sim, delay, selected, cutting, onPick }: { r: Route; sim: boolean; delay: number | undefined; selected: boolean; cutting: number | null; onPick: (i: number) => void }) {
  const later = delay === undefined ? undefined : { animationDelay: `${delay + 0.3}s` }
  return (
    <g data-net={r.net.name} className="cursor-pointer" onClick={(e) => e.stopPropagation()}>
      {r.pieces.map((p, i) => {
        const d = `M${p.a.x} ${p.a.y}L${p.b.x} ${p.b.y}`
        return (
          <g key={`${d}${i}`} onClick={() => onPick(i)}>
            {selected && <path d={d} stroke="#e8f3f6" strokeOpacity={0.35} strokeWidth={9} strokeLinecap="round" />}
            {cutting === i && <path d={d} stroke="#ff6b5e" strokeWidth={6} strokeOpacity={0.8} strokeLinecap="round" />}
            {!sim && <path d={d} pathLength={1} stroke={r.ground ? '#7f9daa' : REST} strokeWidth={2} strokeLinecap="round" className={delay !== undefined ? 'wire-new' : undefined} style={delay !== undefined ? { animationDelay: `${delay + Math.min(i * 0.03, 0.1)}s` } : undefined} />}
            <path d={d} stroke="transparent" strokeWidth={14} />
          </g>
        )
      })}
      {r.ground && r.pieces.map((p, i) => {
        const a = (Math.atan2(p.a.y - p.b.y, p.a.x - p.b.x) * 180) / Math.PI - 90
        return <path key={i} className={later && 'fade-new'} style={later} transform={`translate(${p.a.x} ${p.a.y}) rotate(${a})`} d="M-9 0H9M-5.5 4.5H5.5M-2 9H2" stroke="#7f9daa" strokeWidth={1.8} strokeLinecap="round" />
      })}
      {r.label && <text className={later && 'fade-new'} style={later} x={r.label.x} y={r.label.y} textAnchor="middle" fontSize={11} fill="#a9c3cd" fontFamily="B612" paintOrder="stroke" stroke="#061018" strokeWidth={4}>{r.net.name}</text>}
    </g>
  )
}
