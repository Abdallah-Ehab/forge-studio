import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import uPlot from 'uplot'
import 'uplot/dist/uPlot.min.css'
import { TRACES } from '@/lib/colors'
import type { RunFrames } from '@/lib/frames'
import { si } from '@/lib/units'
import type { Playback } from '@/state/playback'
import { Divider, usePaneSize } from './Panes'
import { Menu, useResize } from './ui'

export interface Trace { channel: string; slot: number }
export const MAX_TRACES = TRACES.length

/** Adds a trace in the first free colour slot, so traces already shown keep theirs. The oldest goes when it's full. */
export function addTrace(list: Trace[], channel: string): Trace[] {
  if (list.some((t) => t.channel === channel)) return list
  const kept = list.length >= MAX_TRACES ? list.slice(1) : list
  const slot = TRACES.findIndex((_, i) => !kept.some((t) => t.slot === i))
  return [...kept, { channel, slot }]
}

/** The visible part of a run in seconds, or null for all of it. Graphs under one view share it. */
export type Zoom = [number, number] | null
export function useZoom(run: RunFrames | null): [Zoom, (z: Zoom) => void] {
  const [state, setState] = useState<{ zoom: Zoom; length: number }>({ zoom: null, length: 0 })
  const length = Math.round((run?.duration ?? 0) * 1e6)
  // A run of another length starts unzoomed. One of the same length keeps the zoom, so changes can be compared.
  return [state.length === length ? state.zoom : null, useCallback((zoom: Zoom) => setState({ zoom, length }), [length])]
}

/** Zooms by `factor` around time `at`, inside the run. Below a few samples there is nothing to see. */
export function zoomed(zoom: Zoom, at: number, factor: number, duration: number, dt: number): Zoom {
  const [from, to] = zoom ?? [0, duration]
  const width = Math.max((to - from) * factor, dt * 8)
  if (width >= duration) return null
  const start = Math.max(0, Math.min(duration - width, at - ((at - from) / (to - from)) * width))
  return [start, start + width]
}

/** One measurement, one axis. Voltage and current always get separate plots. */
export function Scope({ title, unit, run, version, traces, playback, onRemove, choices, onToggle, zoom = null, onZoom, scale = 1, follow }: {
  title: string; unit: string; run: RunFrames; version: number; traces: Trace[]; playback: Playback
  onRemove?: (ch: string) => void; scale?: number
  /** Channels the user can pick for this graph. */
  choices?: string[]; onToggle?: (ch: string) => void
  zoom?: Zoom; onZoom?: (z: Zoom) => void
  /** Live: show this many seconds up to now, so the graph scrolls. */
  follow?: number
}) {
  const plot = useRef<uPlot | null>(null)
  const head = useRef<HTMLDivElement | null>(null)
  const readouts = useRef(new Map<string, HTMLElement>())
  const [hover, setHover] = useState<number | null>(null)
  const names = usePaneSize('signals')
  const small = (follow ?? run.duration) < 1
  const [limits, setLimits] = useState<[number, number] | null>(null)
  const now = useRef({ zoom, onZoom, limits })
  now.current = { zoom, onZoom, limits }
  const show = useCallback((u: uPlot) => {
    const [from, to] = follow ? [playback.t - follow, playback.t] : (now.current.zoom ?? [0, run.duration])
    if (to > from) u.setScale('x', { min: from * (small ? 1000 : 1), max: to * (small ? 1000 : 1) })
  }, [run, small, follow, playback])
  const data = useMemo((): uPlot.AlignedData => {
    const x = new Float64Array(run.count)
    for (let i = 0; i < x.length; i++) x[i] = i * run.dt * (small ? 1000 : 1)
    return [x, ...traces.map((t) => { const c = run.column(t.channel); return scale === 1 ? c : c.map((v) => v * scale) })]
    // `version` changes when samples arrive
  }, [run, traces, small, scale, version]) // eslint-disable-line
  const latest = useRef(data)
  latest.current = data

  const box = useResize((w, h) => { if (w > 0 && h > 0) plot.current?.setSize({ width: w, height: h }) })
  const keys = traces.map((t) => `${t.channel}:${t.slot}`).join()
  useEffect(() => {
    const el = box.current!
    const axis: uPlot.Axis = {
      stroke: '#a9c3cd', font: '11px B612', grid: { stroke: '#12303d', width: 1 }, ticks: { show: false }, gap: 4,
    }
    const u = new uPlot({
      width: el.clientWidth || 300, height: el.clientHeight || 120, legend: { show: false }, padding: [8, 24, 0, 0],
      scales: { x: { time: false }, y: { range: (_, lo, hi) => now.current.limits ?? (lo === null || hi === null ? [0, 1] : uPlot.rangeNum(lo, hi, 0.1, true)) } },
      axes: [{ ...axis, size: 24, values: (_, v) => v.map((x) => (x < 0 ? '' : `${x} ${small ? 'ms' : 's'}`)) }, { ...axis, size: 74, values: (_, v) => v.map((x) => si(x, unit)) }],
      cursor: { points: { size: 8 }, drag: { x: !!onZoom, y: false, setScale: false, dist: 6 }, sync: { key: `scope-${run.runId}` }, y: false },
      series: [{}, ...traces.map((t): uPlot.Series => ({ label: t.channel, stroke: TRACES[t.slot], width: 2, points: { show: false } }))],
      hooks: { setCursor: [(p) => setHover(p.cursor.idx ?? null)], setSelect: [(p) => {
        const { left, width } = p.select
        if (width < 6) return
        const unitScale = small ? 1000 : 1
        const [a, b] = [p.posToVal(left, 'x') / unitScale, p.posToVal(left + width, 'x') / unitScale]
        p.setSelect({ left: 0, width: 0, top: 0, height: 0 }, false)
        if (b - a > run.dt * 4) now.current.onZoom?.([Math.max(0, a), Math.min(run.duration, b)])
      }] },
    }, latest.current, el)
    const line = document.createElement('div')
    line.style.cssText = 'position:absolute;top:0;bottom:0;width:1px;background:#e8f3f6;pointer-events:none;will-change:transform'
    u.over.appendChild(line)
    head.current = line
    let pressed = 0
    u.over.addEventListener('mousedown', (e) => { pressed = e.clientX })
    u.over.addEventListener('wheel', (e) => {
      const set = now.current.onZoom
      if (!set) return
      e.preventDefault()
      const { left, width } = u.over.getBoundingClientRect()
      const [from, to] = now.current.zoom ?? [0, run.duration]
      if (Math.abs(e.deltaX) > Math.abs(e.deltaY) || e.shiftKey) { // sideways
        const by = Math.max(-from, Math.min(run.duration - to, (((e.deltaX || e.deltaY) / width) * (to - from))))
        if (now.current.zoom) set([from + by, to + by])
      } else set(zoomed(now.current.zoom, from + ((e.clientX - left) / width) * (to - from), Math.exp(e.deltaY * 0.002), run.duration, run.dt))
    }, { passive: false })
    u.over.addEventListener('dblclick', () => now.current.onZoom?.(null))
    u.over.addEventListener('click', (e) => {
      if (Math.abs(e.clientX - pressed) > 5) return // that was a selection
      if (follow) return
      const x = u.posToVal(u.cursor.left ?? 0, 'x')
      playback.pause()
      playback.seek(small ? x / 1000 : x)
    })
    plot.current = u
    show(u)
    playback.kick()
    return () => { u.destroy(); plot.current = null }
  }, [keys, run, unit, small, playback, follow]) // eslint-disable-line
  useEffect(() => { const u = plot.current; if (u) { u.setData(data); show(u) } }, [data, zoom, limits, show])

  useEffect(() => playback.onTick((t) => {
    const u = plot.current
    if (!u || !head.current || !u.data[0].length) return
    if (follow) { show(u); head.current.style.display = 'none'; return }
    const [from, to] = now.current.zoom ?? [0, Infinity]
    head.current.style.display = t < from || t > to ? 'none' : ''
    head.current.style.transform = `translateX(${u.valToPos(small ? t * 1000 : t, 'x')}px)`
  }), [playback, small, follow, show])
  useEffect(() => { playback.kick() }, [zoom, playback])
  useEffect(() => playback.onReadout((t) => {
    if (hover === null) for (const [ch, el] of readouts.current) el.textContent = si(run.value(ch, t) * scale, unit)
  }), [playback, run, unit, hover, scale])
  useEffect(() => {
    if (hover === null) { playback.kick(); return }
    for (const [ch, el] of readouts.current) el.textContent = si(run.value(ch, hover * run.dt) * scale, unit)
  }, [hover, run, unit, scale, playback])

  return (
    <section aria-label={title} data-testid={`scope-${unit}`} className="flex min-h-0 min-w-0 border-t border-edge">
      <div className="w-[200px] max-w-[70%] shrink-0 overflow-y-auto bg-panel px-3 py-2" style={{ width: names }}>
        <div className="flex items-center gap-1">
          <h3 className="mr-auto text-sm font-semibold">{title}</h3>
          {zoom && onZoom && <button className="rounded border border-edge2 bg-raised px-1.5 text-xs leading-5 hover:border-dim" onClick={() => onZoom(null)}>Show all</button>}
          <Menu label={choices ? 'Signals' : 'Scale'} name={`${title} graph settings`}>
            {choices && onToggle && <Signals choices={choices} traces={traces} onToggle={onToggle} />}
            <Limits unit={unit} value={limits} onChange={setLimits} current={() => { const y = plot.current?.scales.y; return [y?.min ?? 0, y?.max ?? 1] }} />
            {onZoom && <p className="mt-3 text-xs text-soft">Drag across the graph to zoom in, or use the mouse wheel. Double-click to see everything again. A click jumps to that moment.</p>}
          </Menu>
        </div>
        <ul className="mt-1">
          {traces.map((t) => (
            <li key={t.channel} className="flex items-start gap-1.5 text-sm">
              <span className="mt-2.5 h-0.5 w-3.5 shrink-0" style={{ background: TRACES[t.slot] }} />
              <span className="min-w-0 [overflow-wrap:anywhere]" title={t.channel}>{traceLabel(t.channel)}</span>
              <span className="mt-0.5 ml-auto h-4 w-[74px] shrink-0 text-right font-read text-xs leading-4 whitespace-nowrap [contain:strict]" ref={(el) => { if (el) readouts.current.set(t.channel, el); else readouts.current.delete(t.channel) }} />
              {onRemove && <button className="px-1 text-dim hover:text-ink" aria-label={`Remove ${t.channel}`} onClick={() => onRemove(t.channel)}>×</button>}
            </li>
          ))}
        </ul>
      </div>
      <Divider id="signals" label="Width of the signal names" axis="x" sizes="before" min={150} rest={160} />
      <div ref={box} className="screen min-w-0 flex-1 overflow-hidden" />
    </section>
  )
}

function Signals({ choices, traces, onToggle }: { choices: string[]; traces: Trace[]; onToggle: (ch: string) => void }) {
  const [search, setSearch] = useState('')
  const full = traces.length >= MAX_TRACES
  const found = choices.filter((c) => traceLabel(c).toLowerCase().includes(search.trim().toLowerCase()))
  return (
    <fieldset className="mb-3 border-b border-edge pb-3">
      <legend className="mb-1 font-semibold">Signals</legend>
      {choices.length > 8 && <input className="field mb-1.5" type="search" aria-label="Find a signal" placeholder="Find" value={search} onChange={(e) => setSearch(e.target.value)} />}
      <div className="grid max-h-52 gap-0.5 overflow-y-auto">
        {found.map((c) => {
          const on = traces.find((t) => t.channel === c)
          return (
            <label key={c} className={`flex items-center gap-2 ${full && !on ? 'text-dim' : ''}`}>
              <input type="checkbox" checked={!!on} disabled={full && !on} onChange={() => onToggle(c)} style={{ accentColor: on && TRACES[on.slot] }} />{traceLabel(c)}
            </label>
          )
        })}
        {!found.length && <p className="text-soft">Nothing found.</p>}
      </div>
      {full && <p className="mt-1.5 text-xs text-soft">A graph shows up to {MAX_TRACES} signals. Remove one to add another.</p>}
    </fieldset>
  )
}

function Limits({ unit, value, onChange, current }: { unit: string; value: [number, number] | null; onChange: (v: [number, number] | null) => void; current: () => [number, number] }) {
  const [text, setText] = useState(() => (value ?? current()).map((v) => String(Number(v.toPrecision(3)))) as [string, string])
  const set = (next: [string, string]) => {
    setText(next)
    const [lo, hi] = next.map((v) => (v.trim() ? Number(v) : NaN)) as [number, number]
    if (lo < hi) onChange([lo, hi])
  }
  const bad = value !== null && !(Number(text[0]) < Number(text[1]))
  return (
    <fieldset>
      <legend className="mb-1 font-semibold">Vertical scale</legend>
      <label className="flex items-center gap-2"><input type="checkbox" className="accent-beam" checked={value === null} onChange={(e) => { if (e.target.checked) onChange(null); else set(text) }} />Fit to the signals</label>
      <div className="mt-1.5 flex items-center gap-1.5">
        <input className="field" inputMode="decimal" aria-label="Lowest value" value={text[0]} disabled={value === null} onChange={(e) => set([e.target.value, text[1]])} />to
        <input className="field" inputMode="decimal" aria-label="Highest value" value={text[1]} disabled={value === null} onChange={(e) => set([text[0], e.target.value])} />{unit}
      </div>
      {bad && <p className="mt-1 text-xs text-bad">The first number must be lower than the second.</p>}
    </fieldset>
  )
}

/** "I(U2.VM)" -> "U2 VM" : the plot already says what is measured. */
export function traceLabel(ch: string): string {
  const m = /^(\w+)\((.+)\)$/.exec(ch)
  if (!m) return ch
  return { tau_req: 'Needed', tau_avail: 'Motor limit', tau: 'Applied' }[m[1]!] ?? m[2]!.replace('.', ' ')
}
