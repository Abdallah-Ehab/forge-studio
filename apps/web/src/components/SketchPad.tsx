import { useEffect, useMemo, useRef, useState, type PointerEvent } from 'react'
import { between, crosses, drawable, layers, pathOf, toSvg, type Outline, type Point } from '@/lib/sketch'

/** `outlines` and `size` are for drawing on. `inner` is how far from the left edge it begins. */
export interface Sketch { svg: string; width: number; spin: boolean; inner: number; outlines: Outline[]; size: number }

const SIZES = [20, 50, 100, 200, 400]
const EMPTY: Outline = { points: [], smooth: false }

/** A sheet of squared paper: click points, and they become the outline of a part. */
export function SketchPad({ start, onDone, onClose }: { start: Sketch | null; onDone: (sketch: Sketch) => void; onClose: () => void }) {
  const [size, setSize] = useState(start?.size ?? 100)
  const [outlines, setOutlines] = useState<Outline[]>(start?.outlines ?? [EMPTY])
  const [active, setActive] = useState(0)
  const [chosen, setChosen] = useState<number | null>(null)
  const [spin, setSpin] = useState(start?.spin ?? false)
  const past = useRef<Outline[][]>([])
  const drag = useRef<{ index: number; saved: boolean } | null>(null)
  const sheet = useRef<SVGSVGElement>(null)
  const shape = useRef<SVGGElement>(null)
  const dialog = useRef<HTMLDialogElement>(null)
  useEffect(() => { const d = dialog.current; if (d && !d.open) d.showModal() }, [])

  const now = outlines[active] ?? EMPTY
  const step = size / 100 // the finest square: 1 mm on 100 mm
  const change = (next: Outline, save = true) => {
    if (save) past.current = [...past.current.slice(-99), outlines]
    setOutlines(outlines.map((o, i) => (i === active ? next : o)))
  }
  const back = () => {
    const last = past.current.pop()
    if (!last) return
    setOutlines(last)
    setActive(Math.min(active, last.length - 1))
    setChosen(null)
  }
  const where = (e: PointerEvent): Point => {
    const box = sheet.current!.getBoundingClientRect()
    const snap = (v: number) => Math.max(0, Math.min(size, Math.round(v / step) * step))
    return [snap(((e.clientX - box.left) / box.width) * size), snap((1 - (e.clientY - box.top) / box.height) * size)]
  }
  const down = (e: PointerEvent) => {
    if (e.button !== 0) return
    e.currentTarget.setPointerCapture(e.pointerId)
    const p = where(e)
    const reach = size / 45
    const hit = now.points.findIndex((q) => Math.hypot(q[0] - p[0], q[1] - p[1]) < reach)
    if (hit >= 0) { drag.current = { index: hit, saved: false }; setChosen(hit); return }
    const index = between(now, p, reach) ?? now.points.length
    change({ ...now, points: [...now.points.slice(0, index), p, ...now.points.slice(index)] })
    drag.current = { index, saved: true }
    setChosen(index)
  }
  const move = (e: PointerEvent) => {
    const d = drag.current
    if (!d) return
    const p = where(e)
    const old = now.points[d.index]
    if (!old || (old[0] === p[0] && old[1] === p[1])) return
    change({ ...now, points: now.points.map((q, i) => (i === d.index ? p : q)) }, !d.saved)
    d.saved = true
  }
  const remove = () => {
    if (chosen === null) return
    change({ ...now, points: now.points.filter((_, i) => i !== chosen) })
    setChosen(null)
  }
  const ready = drawable(outlines)
  const drawn = useMemo(() => layers(outlines), [outlines])
  const wrong = ready.some(crosses) ? 'The line crosses itself. Drag a point until it doesn’t.' : null
  const use = () => {
    const box = shape.current!.getBBox() // curves go a little beyond their points
    const round = (v: number) => Math.round(v * 100) / 100
    onDone({ svg: toSvg(outlines, size, spin, box), width: round(box.width), spin, inner: Math.max(0, round(box.x)), outlines, size })
  }
  const px = (p: Point): Point => [p[0], size - p[1]]
  const lines = Array.from({ length: 21 }, (_, i) => (i * size) / 20)
  return (
    <dialog ref={dialog} aria-label="Draw a shape" className="m-auto w-[min(94vw,980px)] rounded border border-edge2 bg-panel p-4 text-sm text-ink backdrop:bg-black/60"
      onCancel={(e) => { e.preventDefault(); onClose() }}
      onKeyDown={(e) => {
        e.stopPropagation()
        if ((e.key === 'Delete' || e.key === 'Backspace') && chosen !== null) { e.preventDefault(); remove() }
        if (e.key.toLowerCase() === 'z' && (e.ctrlKey || e.metaKey)) { e.preventDefault(); back() }
      }}>
      <div className="flex flex-wrap gap-4 md:flex-nowrap">
        <svg ref={sheet} data-testid="sketch-sheet" viewBox={`0 0 ${size} ${size}`} className="aspect-square h-[min(78vh,640px)] max-w-full shrink-0 cursor-crosshair touch-none rounded border border-edge bg-screen"
          onPointerDown={down} onPointerMove={move} onPointerUp={() => { drag.current = null }} onPointerCancel={() => { drag.current = null }}>
          {lines.map((v, i) => <path key={v} d={`M${v} 0 V${size} M0 ${v} H${size}`} className={i % 2 ? 'stroke-edge/40' : 'stroke-edge'} strokeWidth={size / 800} fill="none" />)}
          <mask id="sketch-holes">{drawn.map((l, i) => <path key={i} d={pathOf(l.outline, px, spin)} fill={l.hole ? 'black' : 'white'} />)}</mask>
          <rect width={size} height={size} mask="url(#sketch-holes)" className="fill-beam/20" />
          <g ref={shape}>{drawn.filter((l) => !l.hole).map((l, i) => <path key={i} d={pathOf(l.outline, px, spin)} fill="none" />)}</g>
          {outlines.map((o, i) => <path key={i} d={pathOf(o, px, spin)} fill="none" className={i === active ? 'stroke-beam' : 'stroke-soft'} strokeWidth={size / 300} />)}
          {spin && <path d={`M0 0 V${size}`} className="stroke-warn" strokeWidth={size / 120} strokeDasharray={`${size / 40} ${size / 80}`} />}
          {now.points.map((p, i) => <circle key={i} cx={p[0]} cy={size - p[1]} r={size / 90} className={i === chosen ? 'fill-warn' : 'fill-ink'} />)}
        </svg>
        <div className="flex min-w-60 flex-1 flex-col gap-3">
          <h2 className="text-base font-semibold">Draw a shape</h2>
          <p className="text-soft">Click to set points around the shape. Drag a point to move it, or click on a line to add one there.</p>
          <label>Paper<select className="field mt-1" value={size} onChange={(e) => {
            const next = Number(e.target.value)
            past.current = []
            setOutlines(outlines.map((o) => ({ ...o, points: o.points.map(([x, y]): Point => [(x * next) / size, (y * next) / size]) })))
            setSize(next)
          }}>{SIZES.map((s) => <option key={s} value={s}>{s} × {s} mm</option>)}</select></label>
          <label className="flex items-center gap-2"><input type="checkbox" className="accent-beam" checked={now.smooth} onChange={(e) => change({ ...now, smooth: e.target.checked })} />Smooth line, without corners</label>
          <fieldset><legend>Make it</legend>
            <label className="mt-1 flex items-center gap-2"><input type="radio" name="make" className="accent-beam" checked={!spin} onChange={() => setSpin(false)} />Thick, like a plate</label>
            <label className="mt-1 flex items-center gap-2"><input type="radio" name="make" className="accent-beam" checked={spin} onChange={() => setSpin(true)} />Round, like on a potter’s wheel</label>
            {spin && <p className="mt-1 text-soft">It turns around the dashed line on the left. Draw the right half of a cut through the middle.</p>}
          </fieldset>
          <div className="flex flex-wrap gap-2">
            <button type="button" className="btn" disabled={!past.current.length} onClick={back}>Undo</button>
            <button type="button" className="btn" disabled={chosen === null} onClick={remove}>Remove the point</button>
            <button type="button" className="btn" disabled={now.points.length < 3} onClick={() => { past.current = [...past.current, outlines]; setOutlines([...outlines, EMPTY]); setActive(outlines.length); setChosen(null) }}>Add a hole</button>
          </div>
          {outlines.length > 1 && <div role="radiogroup" aria-label="Line" className="flex flex-wrap gap-2">{outlines.map((_, i) => <button key={i} type="button" role="radio" aria-checked={i === active} className={`btn ${i === active ? 'border-beam' : ''}`} onClick={() => { setActive(i); setChosen(null) }}>{i ? `Hole ${i}` : 'Outside'}</button>)}</div>}
          {chosen !== null && now.points[chosen] && <p className="text-soft" aria-live="polite">Point at <span className="font-read text-ink">{now.points[chosen]!.map((v) => Math.round(v * 100) / 100).join(', ')}</span> mm</p>}
          {wrong && <p role="alert" className="text-bad">{wrong}</p>}
          <div className="mt-auto flex gap-2">
            <button type="button" className="btn btn-main" disabled={!ready.length || !!wrong} onClick={use}>Use this shape</button>
            <button type="button" className="btn" onClick={onClose}>Cancel</button>
          </div>
        </div>
      </div>
    </dialog>
  )
}
