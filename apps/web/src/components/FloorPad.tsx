import { useEffect, useMemo, useRef, useState, type PointerEvent, type ReactNode } from 'react'
import { flushSync } from 'react-dom'
import type { FloorOut } from '@/lib/floor'
import { humanize } from '@/lib/labels'
import { angleTo, cornersOf, CORNERS, courseOf, doubts, floorWith, into, isIn, MOST, MOST_FAR, MOST_POINTS, nearest, newName, out, paper, resized, snap, trackOf, within, type Box, type Place, type Point, type Track } from '@/lib/track'
import type { FloorSaved } from '@/lib/machine'
import { Segmented } from './ui'

type Picked = { kind: 'line' | 'wall'; index: number; point: number | null } | { kind: 'box'; index: number } | { kind: 'start' } | null
type Pen = 'move' | 'line' | 'wall' | 'box'
type Held = { what: 'point'; index: number } | { what: 'corner'; index: number } | { what: 'turn' } | { what: 'body'; dx: number; dy: number }
const PENS: { value: Pen; label: string }[] = [{ value: 'move', label: 'Move' }, { value: 'line', label: 'Line' }, { value: 'wall', label: 'Wall' }, { value: 'box', label: 'Box' }]
const HELP: Record<Pen, string> = {
  move: 'Drag things to move them. Click a line or a wall to change it: drag its points, or click on it to add one.',
  line: 'Click to set the points of a dark line. Click the first point again to close it.',
  wall: 'Click to set the corners of a wall.',
  box: 'Click where the box should stand.',
}
const flip = (points: Point[]) => points.map(([x, y]) => `${x} ${-y}`).join(' L')
/** How far in front of a thing its handle for turning is. */
const arm = (p: Place, far: number): Point => out(p, [far, 0])

/** The floor from above: a person draws lines and walls, places boxes, and says where the machine starts. */
export function FloorPad({ given, revision, running, save, fresh, onClose }: {
  given: FloorOut; revision: string; running: boolean
  save: (floor: FloorOut['floor'], revision: string) => Promise<FloorSaved>
  /** Reads the floor as it is in the project now. */
  fresh: () => Promise<{ floor: FloorOut | null; revision: string } | null>
  onClose: () => void
}) {
  const [base, setBase] = useState({ out: given, revision })
  const [track, setTrack] = useState(() => trackOf(given.floor))
  const [picked, setPicked] = useState<Picked>(null)
  const [pen, setPen] = useState<Pen>('move')
  const [state, setState] = useState<'open' | 'saving' | 'conflict'>('open')
  const [error, setError] = useState<string | null>(null)
  const [past, setPast] = useState<Track[]>([])
  const held = useRef<{ grip: Held; saved: boolean } | null>(null)
  const sheet = useRef<SVGSVGElement>(null)
  const dialog = useRef<HTMLDialogElement>(null)
  useEffect(() => { const d = dialog.current; if (d && !d.open) d.showModal() }, [])

  const { outline } = base.out
  const front = Math.max(60, ...outline.map((p) => p[0])) + 60
  // The paper keeps its size while something is dragged, or everything would move away below the pointer.
  const [half, setHalf] = useState<Point>(() => paper(track, outline))
  const fit = (t: Track) => setHalf(paper(t, outline))
  const big = Math.max(half[0], half[1])

  const change = (next: Track, keep = true) => {
    if (keep) setPast((p) => [...p.slice(-99), track])
    setTrack(next)
  }
  const back = () => {
    const last = past.at(-1)
    if (!last) return
    setPast(past.slice(0, -1))
    setTrack(last)
    // While a line is drawn, it goes on from the point before.
    const drawn = picked && 'point' in picked && pen === picked.kind ? (pen === 'line' ? last.lines : last.walls)[picked.index] : undefined
    setPicked(drawn && picked && 'point' in picked ? { ...picked, point: drawn.points.length - 1 } : null)
    fit(last)
  }
  const swap = <T,>(list: T[], index: number, item: T) => list.map((x, i) => (i === index ? item : x))
  const box = picked?.kind === 'box' ? track.boxes[picked.index] : undefined
  const line = picked?.kind === 'line' ? track.lines[picked.index] : undefined
  const wall = picked?.kind === 'wall' ? track.walls[picked.index] : undefined
  const stroke = line ?? wall
  const setBox = (b: Box, keep = true) => { if (picked?.kind === 'box') change({ ...track, boxes: swap(track.boxes, picked.index, b) }, keep) }
  const setPoints = (points: Point[], keep = true) => {
    if (picked?.kind === 'line') change({ ...track, lines: swap(track.lines, picked.index, { ...line!, points }) }, keep)
    if (picked?.kind === 'wall') change({ ...track, walls: swap(track.walls, picked.index, { ...wall!, points }) }, keep)
  }
  const asLine = (s: typeof line | typeof wall) => ({ points: s!.points, smooth: 'smooth' in s! && s.smooth, closed: 'closed' in s! && s.closed })

  /** The place below the pointer in mm, and how much a finger's width is. */
  const where = (e: PointerEvent): { p: Point; reach: number } => {
    const m = sheet.current!.getScreenCTM()!
    return { p: [(e.clientX - m.e) / m.a, -(e.clientY - m.f) / m.d], reach: 10 / m.a }
  }
  const hold = (grip: Held, saved = false) => { held.current = { grip, saved } }
  // A number that somebody has just typed belongs to what is picked now. So the field is finished, and only then the click counts,
  // with the drawing as it is after that.
  const press = useRef<(e: PointerEvent) => void>(() => undefined)
  const down = (e: PointerEvent) => {
    const field = document.activeElement
    if (field instanceof HTMLInputElement && dialog.current?.contains(field)) flushSync(() => field.blur())
    press.current(e)
  }
  press.current = (e) => {
    if (e.button !== 0 || state !== 'open') return
    e.currentTarget.setPointerCapture(e.pointerId)
    const { p, reach } = where(e)
    const close = (q: Point) => Math.hypot(q[0] - p[0], q[1] - p[1]) < reach
    const at: Point = [snap(p[0]), snap(p[1])]
    if (pen === 'box') {
      if (track.boxes.length >= MOST.box) return
      change({ ...track, boxes: [...track.boxes, { id: newName(track, 'box'), x: at[0], y: at[1], width: 150, depth: 150, height: 150, turned: 0 }] })
      setPicked({ kind: 'box', index: track.boxes.length })
      setPen('move')
      return
    }
    if (pen !== 'move') {
      if (picked?.kind === pen && picked.point !== null && stroke) {
        if (pen === 'line' && stroke.points.length > 2 && close(stroke.points[0]!)) { change({ ...track, lines: swap(track.lines, picked.index, { ...line!, closed: true }) }); setPen('move'); return }
        if (stroke.points.length >= MOST_POINTS) return
        setPoints([...stroke.points, at])
        setPicked({ ...picked, point: stroke.points.length })
        hold({ what: 'point', index: stroke.points.length }, true)
        return
      }
      const count = pen === 'line' ? track.lines.length : track.walls.length
      if (count >= MOST[pen]) return
      change(pen === 'line' ? { ...track, lines: [...track.lines, { points: [at], width: 20, smooth: true, closed: false }] }
        : { ...track, walls: [...track.walls, { id: newName(track, 'wall'), points: [at], height: 150 }] })
      setPicked({ kind: pen, index: count, point: 0 })
      return
    }
    // What is picked comes first, with its handles. Then everything else, from top to bottom.
    if (stroke && picked && 'point' in picked) {
      const point = stroke.points.findIndex(close)
      if (point >= 0) { setPicked({ ...picked, point }); hold({ what: 'point', index: point }); return }
      const spot = nearest(asLine(stroke), p)
      if (spot.far < reach && stroke.points.length < MOST_POINTS) {
        setPoints([...stroke.points.slice(0, spot.index), at, ...stroke.points.slice(spot.index)])
        setPicked({ ...picked, point: spot.index })
        hold({ what: 'point', index: spot.index }, true)
        return
      }
    }
    if (box) {
      const corner = cornersOf(box).findIndex(close)
      if (corner >= 0) { hold({ what: 'corner', index: corner }); return }
      if (close(arm(box, box.width / 2 + big / 14))) { hold({ what: 'turn' }); return }
    }
    if (close(arm(track.start, front))) { setPicked({ kind: 'start' }); hold({ what: 'turn' }); return }
    const inBox = track.boxes.findLastIndex((b) => isIn(b, p))
    if (inBox >= 0) { const b = track.boxes[inBox]!; setPicked({ kind: 'box', index: inBox }); hold({ what: 'body', dx: b.x - p[0], dy: b.y - p[1] }); return }
    if (within(outline, into(track.start, p))) { setPicked({ kind: 'start' }); hold({ what: 'body', dx: track.start.x - p[0], dy: track.start.y - p[1] }); return }
    const onLine = track.lines.findIndex((l) => nearest(l, p).far < Math.max(reach, l.width / 2))
    if (onLine >= 0) { setPicked({ kind: 'line', index: onLine, point: null }); return }
    const onWall = track.walls.findIndex((w) => nearest(asLine(w), p).far < reach)
    setPicked(onWall >= 0 ? { kind: 'wall', index: onWall, point: null } : null)
  }
  const move = (e: PointerEvent) => {
    const h = held.current
    if (!h) return
    const { p } = where(e)
    const { grip } = h
    const keep = !h.saved
    if (grip.what === 'point' && stroke) {
      const at: Point = [snap(p[0]), snap(p[1])]
      const old = stroke.points[grip.index]
      if (!old || (old[0] === at[0] && old[1] === at[1])) return
      setPoints(swap(stroke.points, grip.index, at), keep)
    } else if (box && grip.what !== 'point') {
      const next = grip.what === 'corner' ? resized(box, grip.index, p) : grip.what === 'turn' ? { ...box, turned: angleTo(box, p) } : { ...box, x: snap(p[0] + grip.dx), y: snap(p[1] + grip.dy) }
      if (JSON.stringify(next) === JSON.stringify(box)) return
      setBox(next, keep)
    } else if (picked?.kind === 'start') {
      const s = track.start
      const next = grip.what === 'turn' ? { ...s, turned: angleTo(s, p) } : grip.what === 'body' ? { ...s, x: snap(p[0] + grip.dx), y: snap(p[1] + grip.dy) } : s
      if (JSON.stringify(next) === JSON.stringify(s)) return
      change({ ...track, start: next }, keep)
    } else return
    h.saved = true
  }
  const up = () => { held.current = null }
  const without = <T,>(list: T[], index: number) => list.filter((_, i) => i !== index)
  const removeAll = () => {
    if (!picked || picked.kind === 'start') return
    change(picked.kind === 'box' ? { ...track, boxes: without(track.boxes, picked.index) } : picked.kind === 'line' ? { ...track, lines: without(track.lines, picked.index) } : { ...track, walls: without(track.walls, picked.index) })
    setPicked(null)
  }
  const remove = () => {
    if (!stroke || !picked || !('point' in picked) || picked.point === null || stroke.points.length < 3) { removeAll(); return }
    setPoints(without(stroke.points, picked.point))
    setPicked({ ...picked, point: null })
  }
  const choose = (next: Pen) => { setPen(next); if (next !== 'move') setPicked(null) }

  const send = async (on: typeof base) => {
    setState('saving')
    setError(null)
    const r = await save(floorWith(on.out.floor, track), on.revision)
    if (r === 'saved') { onClose(); return }
    setState(r === 'conflict' ? 'conflict' : 'open')
    if (typeof r === 'object') setError(r.error)
  }
  const after = async (mine: boolean) => {
    const now = await fresh()
    if (!now) { setState('open'); setError('The floor couldn’t be read, so nothing was saved. Your drawing is still here. Try it again.'); return }
    if (!now.floor) { setState('open'); setError('Somebody has taken the floor away. Close this and put the machine on a floor again.'); return }
    const next = { out: now.floor, revision: now.revision }
    setBase(next)
    if (mine) { await send(next); return }
    const theirs = trackOf(now.floor.floor)
    setTrack(theirs)
    setPast([]) // with Undo, the old drawing would come back and be saved over theirs without a question
    setPicked(null)
    fit(theirs)
    setState('open')
  }

  const warnings = useMemo(() => doubts(track, outline), [track, outline])
  const loose = [...track.lines, ...track.walls].some((l) => l.points.length < 2)
  const grid = big > 2500 ? 500 : 100
  const marks = (h: number) => { const n = Math.floor(h / grid); return Array.from({ length: 2 * n + 1 }, (_, i) => (i - n) * grid) }
  const r = big / 75
  const thin = big / 350
  const start = arm(track.start, front)
  const tool = box && arm(box, box.width / 2 + big / 14)
  return (
    <dialog ref={dialog} aria-label="Edit the floor" className="m-auto w-[min(96vw,1280px)] rounded border border-edge2 bg-panel p-4 text-sm text-ink backdrop:bg-black/60"
      onCancel={(e) => { e.preventDefault(); if (past.length) setError('You have changed the floor. Save it, or press Cancel to throw your changes away.'); else onClose() }}
      onKeyDown={(e) => {
        e.stopPropagation()
        if (e.target instanceof HTMLInputElement && e.target.type === 'text') return
        if (e.key === 'Delete' || e.key === 'Backspace') { e.preventDefault(); remove() }
        if (e.key === 'Enter' && pen !== 'move') { e.preventDefault(); setPen('move') }
        if (e.key === 'Escape' && pen !== 'move') { e.preventDefault(); setPen('move') }
        if (e.key.toLowerCase() === 'z' && (e.ctrlKey || e.metaKey)) { e.preventDefault(); back() }
      }}>
      <div className="flex flex-col gap-4 md:flex-row">
        <svg ref={sheet} data-testid="floor-sheet" viewBox={`${-half[0]} ${-half[1]} ${2 * half[0]} ${2 * half[1]}`} className={`h-[min(78vh,680px)] min-w-0 flex-1 touch-none rounded border border-edge bg-screen ${pen === 'move' ? 'cursor-default' : 'cursor-crosshair'}`}
          onPointerDown={down} onPointerMove={move} onPointerUp={up} onPointerCancel={up}>
          {track.room ? <rect x={-track.room.width / 2} y={-track.room.depth / 2} width={track.room.width} height={track.room.depth} fill="#8fa9b4" fillOpacity={0.55} className="stroke-beam" strokeWidth={2 * thin} />
            : <rect x={-half[0]} y={-half[1]} width={2 * half[0]} height={2 * half[1]} fill="#8fa9b4" fillOpacity={0.45} />}
          <path d={[...marks(half[0]).map((x) => `M${x} ${-half[1]}V${half[1]}`), ...marks(half[1]).map((y) => `M${-half[0]} ${y}H${half[0]}`)].join('')} stroke="#04080b" strokeOpacity={0.14} strokeWidth={thin / 2} fill="none" />
          {track.lines.map((l, i) => l.points.length > 1 && <path key={i} data-testid="floor-line" d={`M${flip(courseOf(l.points, l.smooth, l.closed))}`} fill="none" stroke="#04080b" strokeWidth={l.width} strokeLinejoin="round" />)}
          {track.walls.map((w, i) => w.points.length > 1 && <path key={i} d={`M${flip(w.points)}`} fill="none" stroke="#1d5a75" strokeWidth={Math.max(10, 2 * thin)} strokeLinejoin="round" strokeLinecap="square" />)}
          {track.boxes.map((b, i) => <path key={b.id} data-testid={`floor-${b.id}`} d={`M${flip(cornersOf(b))}Z`} fill="#c98a3c" fillOpacity={0.85} stroke={box === b ? '#ffd23e' : '#5b3a10'} strokeWidth={box === b ? 2 * thin : thin} aria-label={`Box ${i + 1}`} />)}
          <path d={outline.length > 2 ? `M${flip(outline.map((p) => out(track.start, p)))}Z` : ''} fill="#2fa7d0" fillOpacity={0.45} stroke={picked?.kind === 'start' ? '#ffd23e' : '#0b3b50'} strokeWidth={1.5 * thin} />
          <path d={`M${flip([[track.start.x, track.start.y], start])}`} stroke="#0b3b50" strokeWidth={1.5 * thin} />
          <circle cx={start[0]} cy={-start[1]} r={r} fill={picked?.kind === 'start' ? '#ffd23e' : '#0b3b50'} data-testid="floor-start-turn" />
          {stroke && <path d={`M${flip(courseOf(stroke.points, asLine(stroke).smooth, asLine(stroke).closed))}`} fill="none" stroke="#ffd23e" strokeWidth={thin} />}
          {stroke && picked && 'point' in picked && stroke.points.map((p, i) => <circle key={i} cx={p[0]} cy={-p[1]} r={r} fill={i === picked.point ? '#ff9a4d' : '#ffd23e'} stroke="#04080b" strokeWidth={thin / 2} />)}
          {box && tool && <>
            <path d={`M${flip([[box.x, box.y], tool])}`} stroke="#ffd23e" strokeWidth={thin} />
            <circle cx={tool[0]} cy={-tool[1]} r={r} fill="#ffd23e" stroke="#04080b" strokeWidth={thin / 2} />
            {cornersOf(box).map((p, i) => <rect key={CORNERS[i]!.join()} x={p[0] - r} y={-p[1] - r} width={2 * r} height={2 * r} fill="#ffd23e" stroke="#04080b" strokeWidth={thin / 2} />)}
          </>}
        </svg>
        <div className="flex shrink-0 flex-col gap-3 md:w-72">
          <h2 className="text-base font-semibold">Edit the floor</h2>
          <div className="flex"><Segmented label="Tool" value={pen} onChange={choose} options={PENS} /></div>
          <p className="min-h-10 text-soft">{HELP[pen]}{(pen === 'line' || pen === 'wall') && !!stroke && ' Press Enter when it is finished.'}</p>
          {line && picked && 'index' in picked && <Card key={`line-${picked.index}`} title="Line">
            <Num label="Width" value={line.width} least={5} most={200} set={(width) => change({ ...track, lines: swap(track.lines, picked!.kind === 'line' ? picked!.index : -1, { ...line, width }) })} />
            <Tick label="Smooth, without corners" on={line.smooth} set={(smooth) => change({ ...track, lines: track.lines.map((l) => (l === line ? { ...l, smooth } : l)) })} />
            <Tick label="Closed, like a race track" on={line.closed} set={(closed) => change({ ...track, lines: track.lines.map((l) => (l === line ? { ...l, closed } : l)) })} />
          </Card>}
          {wall && <Card key={wall.id} title={humanize(wall.id)}><Num label="Height" value={wall.height} least={10} most={2000} set={(height) => change({ ...track, walls: track.walls.map((w) => (w === wall ? { ...w, height } : w)) })} /></Card>}
          {box && <Card key={box.id} title={humanize(box.id)}>
            <Num label="Width" value={box.width} least={10} most={5000} set={(width) => setBox({ ...box, width })} />
            <Num label="Depth" value={box.depth} least={10} most={5000} set={(depth) => setBox({ ...box, depth })} />
            <Num label="Height" value={box.height} least={10} most={2000} set={(height) => setBox({ ...box, height })} />
            <Num label="Turned" unit="°" value={box.turned} least={-360} most={360} set={(turned) => setBox({ ...box, turned })} />
          </Card>}
          {picked?.kind === 'start' && <Card title="Start of the machine">
            {(['x', 'y'] as const).map((k) => <Num key={k} label={k === 'x' ? 'To the right' : 'Up'} value={track.start[k]} least={-MOST_FAR} most={MOST_FAR} set={(v) => change({ ...track, start: { ...track.start, [k]: v } })} />)}
            <Num label="Turned" unit="°" value={track.start.turned} least={-360} most={360} set={(turned) => change({ ...track, start: { ...track.start, turned } })} />
          </Card>}
          {!picked && <Card title="Room">
            <Tick label="Walls around the floor" on={!!track.room} set={(on) => { const next = { ...track, room: on ? { width: 1500, depth: 1000 } : null }; change(next); fit(next) }} />
            {track.room && (['width', 'depth'] as const).map((k) => <Num key={k} label={k === 'width' ? 'Width' : 'Depth'} value={track.room![k]} least={200} most={20_000} set={(v) => { const next = { ...track, room: { ...track.room!, [k]: v } }; change(next); fit(next) }} />)}
          </Card>}
          <div className="flex flex-wrap gap-2">
            <button type="button" className="btn" disabled={!past.length} onClick={back}>Undo</button>
            {picked && picked.kind !== 'start' && <button type="button" className="btn" onClick={remove}>{stroke && 'point' in picked && picked.point !== null && stroke.points.length > 2 ? 'Remove the point' : `Remove the ${picked.kind}`}</button>}
          </div>
          {!!warnings.length && <ul className="grid gap-1 text-warn" aria-live="polite">{warnings.map((w) => <li key={w}>{w}</li>)}</ul>}
          {loose && <p className="text-soft">A line or wall with only one point isn’t saved.</p>}
          {error && <p role="alert" className="text-bad">{error}</p>}
          {state === 'conflict' && <div role="alert" className="grid gap-2 rounded border border-warn p-2">
            <p>Somebody else, such as your agent, has changed the floor since you opened it.</p>
            <div className="flex flex-wrap gap-2"><button type="button" className="btn" onClick={() => void after(false)}>Show theirs</button><button type="button" className="btn" onClick={() => void after(true)}>Save mine over it</button></div>
          </div>}
          <div className="mt-auto grid gap-2">
            {running && <p className="text-soft">Saving stops the machine.</p>}
            <div className="flex gap-2">
              <button type="button" className="btn btn-main" disabled={state !== 'open'} onClick={() => void send(base)}>{state === 'saving' ? 'Saving…' : 'Save the floor'}</button>
              <button type="button" className="btn" onClick={onClose}>Cancel</button>
            </div>
          </div>
        </div>
      </div>
    </dialog>
  )
}

function Card({ title, children }: { title: string; children: ReactNode }) {
  return <fieldset className="grid gap-2 rounded border border-edge2 p-2.5"><legend className="px-1 font-semibold">{title}</legend>{children}</fieldset>
}

function Tick({ label, on, set }: { label: string; on: boolean; set: (on: boolean) => void }) {
  return <label className="flex items-center gap-2"><input type="checkbox" className="accent-beam" checked={on} onChange={(e) => set(e.target.checked)} />{label}</label>
}

/** A number that counts when it is finished: with Enter, or when the field is left. */
function Num({ label, value, unit = 'mm', least, most, set }: { label: string; value: number; unit?: string; least: number; most: number; set: (v: number) => void }) {
  const [text, setText] = useState<string | null>(null)
  const done = () => {
    const v = text === null || !text.trim() ? NaN : Number(text.replace(',', '.'))
    setText(null)
    if (Number.isFinite(v) && v !== value) set(Math.min(most, Math.max(least, v)))
  }
  return (
    <label className="flex items-center justify-between gap-2"><span className="text-soft">{label}</span>
      <span className="flex items-center gap-1.5"><input type="text" inputMode="decimal" className="field w-20 py-1" value={text ?? String(value)} onChange={(e) => setText(e.target.value)} onBlur={done}
        onKeyDown={(e) => { if (e.key === 'Enter') { e.preventDefault(); done() } }} /><span className="w-6">{unit}</span></span></label>
  )
}
