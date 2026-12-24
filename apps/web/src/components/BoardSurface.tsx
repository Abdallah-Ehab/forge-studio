import { useCallback, useEffect, useMemo, useRef, useState, type KeyboardEvent, type PointerEvent } from 'react'
import { GRID, snap, turned, withMoved, type Board, type BoardPart, type Side, type XY } from '@/lib/board'
import { Icon } from './ui'

const COPPER: Record<Side, string> = { top: 'var(--color-heat)', bottom: 'var(--color-volt)' }
const RIM = 6 // mm around the board that the first view shows
interface View { x: number; y: number; w: number; h: number }

/** The board from above. The bottom side is seen through the board, like on a light table. */
export function BoardSurface({ board, side, clearance, selected, onSelect, onMove, onTurn }: {
  board: Board; side: Side | 'both'; clearance: number; selected: string | null
  onSelect: (ref: string | null) => void; onMove: (ref: string, x: number, y: number) => void; onTurn: (ref: string) => void
}) {
  const [width, height] = [board.width?.value ?? 1, board.height?.value ?? 1]
  const whole = useMemo((): View => ({ x: -RIM, y: -RIM, w: width + 2 * RIM, h: height + 2 * RIM }), [width, height])
  const [view, setView] = useState<View>(whole)
  useEffect(() => setView(whole), [whole])
  const svg = useRef<SVGSVGElement>(null)
  const drag = useRef<{ ref: string | null; from: XY; at: XY; view: View; moved: boolean } | null>(null)
  const [held, setHeld] = useState<{ ref: string; x: number; y: number } | null>(null)
  // The part stays where it was dropped until the server's answer is here.
  useEffect(() => { if (!drag.current) setHeld(null) }, [board])
  const shown = useMemo(() => (held ? withMoved(board, held.ref, held.x, held.y) : board), [board, held])

  /** Where the pointer is, in mm. */
  const spot = useCallback((e: { clientX: number; clientY: number }): XY => {
    const m = svg.current!.getScreenCTM()!.inverse()
    return [e.clientX * m.a + m.e, e.clientY * m.d + m.f]
  }, [])
  // React's wheel listener is passive, so zoom needs its own.
  useEffect(() => {
    const el = svg.current!
    const wheel = (e: WheelEvent) => {
      e.preventDefault()
      const [x, y] = spot(e)
      const k = Math.exp(e.deltaY * 0.0012)
      setView((v) => (v.w * k > 4 * whole.w || v.w * k < 8 ? v : { x: x - (x - v.x) * k, y: y - (y - v.y) * k, w: v.w * k, h: v.h * k }))
    }
    el.addEventListener('wheel', wheel, { passive: false })
    return () => el.removeEventListener('wheel', wheel)
  }, [spot, whole])

  const down = (e: PointerEvent, part: BoardPart | null) => {
    if (e.button !== 0 || drag.current) return
    e.stopPropagation()
    svg.current!.setPointerCapture(e.pointerId)
    drag.current = { ref: part?.ref ?? null, from: part ? spot(e) : [e.clientX, e.clientY], at: part ? [part.x, part.y] : [0, 0], view, moved: false }
    onSelect(part?.ref ?? null)
  }
  const move = (e: PointerEvent) => {
    const d = drag.current
    if (!d) return
    if (d.ref) {
      const [x, y] = spot(e)
      const next = { ref: d.ref, x: snap(d.at[0] + x - d.from[0]), y: snap(d.at[1] + y - d.from[1]) }
      if (!d.moved && Math.hypot(x - d.from[0], y - d.from[1]) < 0.8 * GRID) return
      d.moved = true
      setHeld(next)
      return
    }
    const scale = 1 / svg.current!.getScreenCTM()!.a
    setView({ ...d.view, x: d.view.x - (e.clientX - d.from[0]) * scale, y: d.view.y - (e.clientY - d.from[1]) * scale })
  }
  const up = () => {
    const d = drag.current
    drag.current = null
    if (d?.moved && held) onMove(held.ref, held.x, held.y)
  }
  const key = (e: KeyboardEvent, part: BoardPart) => {
    const step = e.shiftKey ? GRID : 4 * GRID
    const by = ({ ArrowLeft: [-step, 0], ArrowRight: [step, 0], ArrowUp: [0, -step], ArrowDown: [0, step] } as Record<string, XY>)[e.key]
    if (by) {
      const at = held?.ref === part.ref ? held : part
      const next = { ref: part.ref, x: snap(at.x + by[0]), y: snap(at.y + by[1]) }
      setHeld(next)
      onMove(next.ref, next.x, next.y)
    } else if (e.key.toLowerCase() === 'r' && !e.ctrlKey && !e.metaKey) onTurn(part.ref)
    else if (e.key === 'Enter' || e.key === ' ') onSelect(part.ref)
    else if (e.key === 'Escape') onSelect(null)
    else return
    e.preventDefault()
  }

  const sides: Side[] = side === 'both' ? ['bottom', 'top'] : [side]
  const ground = new Set(shown.nets.filter((n) => n.kind === 'ground').map((n) => n.name))
  return (
    <div className="graticule relative h-full overflow-hidden">
      <svg ref={svg} viewBox={`${view.x} ${view.y} ${view.w} ${view.h}`} className="h-full w-full touch-none select-none" data-testid="board" role="group"
        aria-label={`Circuit board, ${width} by ${height} mm, from above`} onPointerDown={(e) => down(e, null)} onPointerMove={move} onPointerUp={up} onPointerCancel={up}>
        <rect width={width} height={height} rx={0.3} className="fill-screen stroke-beam" strokeWidth={0.25} />
        {sides.map((s) => (
          <Copper key={s} board={shown} side={s} alone={side !== 'both'} clearance={clearance} ground={ground} width={width} height={height} />
        ))}
        {shown.vias?.map((v, i) => <g key={i}><circle cx={v.x} cy={v.y} r={v.diameter / 2} className="fill-soft" /><circle cx={v.x} cy={v.y} r={v.drill / 2} className="fill-screen" /></g>)}
        {shown.holes.map((h, i) => <circle key={i} cx={h.x} cy={h.y} r={h.diameter / 2} className="fill-chassis stroke-edge2" strokeWidth={0.2}><title>Mounting hole, {h.diameter} mm</title></circle>)}
        {shown.parts.map((p) => <Part key={p.ref} part={p} selected={p.ref === selected} onDown={(e) => down(e, p)} onKey={(e) => key(e, p)} />)}
        <g className="pointer-events-none stroke-live" strokeWidth={0.18} strokeDasharray="0.9 0.6" data-testid="board-threads">
          {shown.missing.map((m, i) => <line key={i} x1={m.a.x} y1={m.a.y} x2={m.b.x} y2={m.b.y} />)}
        </g>
      </svg>
      <button className="btn absolute right-3 top-3" onClick={() => setView(whole)}><Icon name="fit" />Show all</button>
    </div>
  )
}

/** Tracks and ground area of one side. The ground area is cut back around everything else, as it will be. */
function Copper({ board, side, alone, clearance, ground, width, height }: { board: Board; side: Side; alone: boolean; clearance: number; ground: Set<string>; width: number; height: number }) {
  const tracks = board.tracks?.filter((t) => t.layer === side) ?? []
  const line = (points: XY[]) => points.map((p) => p.join(',')).join(' ')
  const pads = alone && board.ground_pour ? board.parts.flatMap((p) => (p.shape?.pads ?? []).filter((a) => a.drill || side === 'top').map((a) => ({ a, at: turned([a.x, a.y], p.rotation), part: p }))) : []
  return (
    <g data-side={side} opacity={alone || side === 'top' ? 1 : 0.8}>
      {alone && board.ground_pour && ground.size > 0 && (
        <g className="pointer-events-none">
          <rect x={0.5} y={0.5} width={width - 1} height={height - 1} fill={COPPER[side]} opacity={0.22} />
          <g className="fill-screen stroke-screen" strokeLinecap="round" strokeLinejoin="round">
            {tracks.filter((t) => !ground.has(t.net)).map((t, i) => <polyline key={i} points={line(t.points)} fill="none" strokeWidth={t.width + 2 * clearance} />)}
            {pads.filter(({ a }) => !a.net || !ground.has(a.net)).map(({ a, at, part }) => {
              const [w, h] = part.rotation % 180 ? [a.h, a.w] : [a.w, a.h]
              return <rect key={`${part.ref}-${a.number}-${a.x}-${a.y}`} x={part.x + at[0] - w / 2 - clearance} y={part.y + at[1] - h / 2 - clearance} width={w + 2 * clearance} height={h + 2 * clearance} rx={a.round ? w / 2 + clearance : clearance} strokeWidth={0} />
            })}
            {board.vias?.filter((v) => !ground.has(v.net)).map((v, i) => <circle key={i} cx={v.x} cy={v.y} r={v.diameter / 2 + clearance} strokeWidth={0} />)}
          </g>
        </g>
      )}
      {tracks.map((t, i) => <polyline key={i} points={line(t.points)} fill="none" stroke={COPPER[side]} strokeWidth={t.width} strokeLinecap="round" strokeLinejoin="round"><title>{t.net}, {t.width} mm wide, on the {side}</title></polyline>)}
    </g>
  )
}

function Part({ part, selected, onDown, onKey }: { part: BoardPart; selected: boolean; onDown: (e: PointerEvent) => void; onKey: (e: KeyboardEvent) => void }) {
  const s = part.shape
  if (!s) return null
  // Text stays readable whichever way the part is turned.
  const upright = part.rotation === 180 ? 180 : part.rotation === 270 ? 180 : 0
  const text = (x: number, y: number, words: string, turn: number, size: number, quiet: boolean) => (
    <text key={`${words}-${x}-${y}`} x={x} y={y} transform={turn ? `rotate(${turn} ${x} ${y})` : undefined} fontSize={size} textAnchor="middle" dominantBaseline="central" paintOrder="stroke" strokeWidth={0.4} className={`stroke-screen ${quiet ? 'fill-soft' : 'fill-ink font-semibold'}`}>{words}</text>
  )
  return (
    <g transform={`translate(${part.x} ${part.y}) rotate(${-part.rotation})`} tabIndex={0} role="button" aria-pressed={selected} data-ref={part.ref} data-at={`${part.x},${part.y},${part.rotation}`}
      aria-label={`${part.ref}, ${part.name}${part.value && part.value !== part.name ? `, ${part.value}` : ''}`} className="cursor-move outline-none [&:focus-visible>.room]:stroke-live" onPointerDown={onDown} onKeyDown={onKey}>
      {s.room.map(([x0, y0, x1, y1], i) => <rect key={i} x={x0} y={y0} width={x1 - x0} height={y1 - y0} className={`room ${selected ? 'fill-beam/15 stroke-beam' : 'fill-beam/5 stroke-transparent'} hover:stroke-edge2`} strokeWidth={0.2} />)}
      {s.pads.map((p, i) => (
        <g key={i}>
          <rect x={p.x - p.w / 2} y={p.y - p.h / 2} width={p.w} height={p.h} rx={p.round ? p.w / 2 : Math.min(p.w, p.h) * 0.12} className={p.drill ? 'fill-soft' : ''} fill={p.drill ? undefined : COPPER.top} />
          {p.drill > 0 && <circle cx={p.x} cy={p.y} r={p.drill / 2} className="fill-screen" />}
          <title>{[`${part.ref}.${p.pin ?? p.number}`, p.net ?? 'not connected'].join(': ')}</title>
        </g>
      ))}
      <g className="pointer-events-none">
        {s.lines.map((l, i) => <polyline key={i} points={l.map((q) => q.join(',')).join(' ')} fill="none" className="stroke-ink" strokeWidth={0.15} />)}
        {s.dot && <circle cx={s.dot[0]} cy={s.dot[1]} r={0.25} className="fill-ink" />}
        {s.labels.map(([x, y, words, up]) => text(x, y, words, (up ? -90 : 0) + upright, 1.15, true))}
        {text(s.name_at[0], s.name_at[1], part.ref, upright, 1.5, false)}
      </g>
    </g>
  )
}
