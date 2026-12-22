import { useEffect, useMemo, useRef, useState } from 'react'
import uPlot from 'uplot'
import 'uplot/dist/uPlot.min.css'
import { TRACES } from '@/lib/colors'
import type { RunFrames } from '@/lib/frames'
import { si } from '@/lib/units'
import type { Playback } from '@/state/playback'
import { useResize } from './ui'

export interface Trace { channel: string; slot: number }
export const MAX_TRACES = TRACES.length

/** Adds a trace in the first free colour slot, so traces already shown keep theirs. The oldest goes when it's full. */
export function addTrace(list: Trace[], channel: string): Trace[] {
  if (list.some((t) => t.channel === channel)) return list
  const kept = list.length >= MAX_TRACES ? list.slice(1) : list
  const slot = TRACES.findIndex((_, i) => !kept.some((t) => t.slot === i))
  return [...kept, { channel, slot }]
}

/** One measurement, one axis. Voltage and current always get separate plots. */
export function Scope({ title, unit, run, version, traces, playback, onRemove, scale = 1 }: {
  title: string; unit: string; run: RunFrames; version: number; traces: Trace[]; playback: Playback
  onRemove?: (ch: string) => void; scale?: number
}) {
  const plot = useRef<uPlot | null>(null)
  const head = useRef<HTMLDivElement | null>(null)
  const readouts = useRef(new Map<string, HTMLElement>())
  const [hover, setHover] = useState<number | null>(null)
  const small = run.duration < 1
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
      stroke: '#b9c2c3', font: '11px B612', grid: { stroke: '#1b3138', width: 1 }, ticks: { show: false }, gap: 4,
    }
    const u = new uPlot({
      width: el.clientWidth || 300, height: el.clientHeight || 120, legend: { show: false }, padding: [8, 24, 0, 0],
      scales: { x: { time: false } },
      axes: [{ ...axis, size: 24, values: (_, v) => v.map((x) => `${x} ${small ? 'ms' : 's'}`) }, { ...axis, size: 74, values: (_, v) => v.map((x) => si(x, unit)) }],
      cursor: { points: { size: 8 }, drag: { x: false, y: false }, sync: { key: `scope-${run.runId}` }, y: false },
      series: [{}, ...traces.map((t): uPlot.Series => ({ label: t.channel, stroke: TRACES[t.slot], width: 2, points: { show: false } }))],
      hooks: { setCursor: [(p) => setHover(p.cursor.idx ?? null)] },
    }, latest.current, el)
    const line = document.createElement('div')
    line.style.cssText = 'position:absolute;top:0;bottom:0;width:1px;background:#edf0ee;pointer-events:none;will-change:transform'
    u.over.appendChild(line)
    head.current = line
    u.over.addEventListener('click', () => {
      const x = u.posToVal(u.cursor.left ?? 0, 'x')
      playback.pause()
      playback.seek(small ? x / 1000 : x)
    })
    plot.current = u
    playback.kick()
    return () => { u.destroy(); plot.current = null }
  }, [keys, run, unit, small, playback]) // eslint-disable-line
  useEffect(() => { plot.current?.setData(data) }, [data])

  useEffect(() => playback.onTick((t) => {
    const u = plot.current
    if (u && head.current && u.data[0].length) head.current.style.transform = `translateX(${u.valToPos(small ? t * 1000 : t, 'x')}px)`
  }), [playback, small])
  useEffect(() => playback.onReadout((t) => {
    if (hover === null) for (const [ch, el] of readouts.current) el.textContent = si(run.value(ch, t) * scale, unit)
  }), [playback, run, unit, hover, scale])
  useEffect(() => {
    if (hover === null) { playback.kick(); return }
    for (const [ch, el] of readouts.current) el.textContent = si(run.value(ch, hover * run.dt) * scale, unit)
  }, [hover, run, unit, scale, playback])

  return (
    <section aria-label={title} data-testid={`scope-${unit}`} className="grid min-h-0 grid-cols-[200px_1fr] border-t border-edge">
      <div className="overflow-y-auto bg-panel px-3 py-2">
        <h3 className="text-sm font-semibold">{title}</h3>
        <ul className="mt-1">
          {traces.map((t) => (
            <li key={t.channel} className="flex items-center gap-1.5 text-sm">
              <span className="h-0.5 w-3.5 shrink-0" style={{ background: TRACES[t.slot] }} />
              <span className="min-w-0 truncate" title={t.channel}>{traceLabel(t.channel)}</span>
              <span className="ml-auto h-4 w-[74px] shrink-0 text-right font-read text-xs leading-4 whitespace-nowrap [contain:strict]" ref={(el) => { if (el) readouts.current.set(t.channel, el); else readouts.current.delete(t.channel) }} />
              {onRemove && <button className="px-1 text-dim hover:text-ink" aria-label={`Remove ${t.channel}`} onClick={() => onRemove(t.channel)}>×</button>}
            </li>
          ))}
        </ul>
      </div>
      <div ref={box} className="screen min-w-0 overflow-hidden" />
    </section>
  )
}

/** "I(U2.VM)" -> "U2 VM" : the plot already says what is measured. */
export function traceLabel(ch: string): string {
  const m = /^(\w+)\((.+)\)$/.exec(ch)
  if (!m) return ch
  return { tau_req: 'Needed', tau_avail: 'Motor limit', tau: 'Applied' }[m[1]!] ?? m[2]!.replace('.', ' ')
}
