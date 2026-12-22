import { useCallback, useRef, useSyncExternalStore, type ReactNode } from 'react'

// Sizes are remembered per browser, and panes with the same id share one, such as two runs side by side.
const KEY = 'forge.panes'
let sizes: Record<string, number> = {}
try { sizes = JSON.parse(localStorage.getItem(KEY) ?? '{}') as Record<string, number> } catch { /* start with the defaults */ }
const listeners = new Set<() => void>()
const subscribe = (l: () => void) => { listeners.add(l); return () => { listeners.delete(l) } }

function setSize(id: string, px: number | null): void {
  const { [id]: _, ...rest } = sizes
  sizes = px === null ? rest : { ...rest, [id]: Math.round(px) }
  try { localStorage.setItem(KEY, JSON.stringify(sizes)) } catch { /* private window: the size just isn't kept */ }
  listeners.forEach((l) => l())
}

/** The size the user chose in px, or undefined for the default. */
export function usePaneSize(id: string): number | undefined { return useSyncExternalStore(subscribe, () => sizes[id]) }

/**
 * A line to drag between two panes. It sizes the pane `before` or `after` it; the other one takes what is left.
 * Arrow keys work too, and a double click brings back the default.
 */
export function Divider({ id, label, axis, sizes: which, min = 120, rest = 160, gap = false }: {
  id: string; label: string; axis: 'x' | 'y'; sizes: 'before' | 'after'; min?: number
  /** What must stay free for everything else, in px. */
  rest?: number
  /** Leave space between the panes, for sheets that lie apart. */
  gap?: boolean
}) {
  const el = useRef<HTMLDivElement>(null)
  const drag = useRef<{ from: number; size: number } | null>(null)
  const sign = which === 'before' ? 1 : -1
  const measure = useCallback(() => {
    const pane = which === 'before' ? el.current!.previousElementSibling! : el.current!.nextElementSibling!
    return pane.getBoundingClientRect()[axis === 'x' ? 'width' : 'height']
  }, [which, axis])
  const resize = (px: number) => {
    const room = el.current!.parentElement!.getBoundingClientRect()[axis === 'x' ? 'width' : 'height']
    setSize(id, Math.max(min, Math.min(room - rest, px)))
  }
  const at = (e: { clientX: number; clientY: number }) => (axis === 'x' ? e.clientX : e.clientY)
  return (
    <div ref={el} role="separator" tabIndex={0} aria-label={label} aria-orientation={axis === 'x' ? 'vertical' : 'horizontal'} title="Drag to resize. Double-click for the normal size."
      className={`group relative z-20 shrink-0 touch-none select-none ${axis === 'x' ? `${gap ? 'w-2' : 'w-0'} cursor-col-resize` : 'h-0 cursor-row-resize'}`}
      onPointerDown={(e) => { if (e.button !== 0) return; e.preventDefault(); e.currentTarget.focus(); e.currentTarget.setPointerCapture(e.pointerId); drag.current = { from: at(e), size: measure() } }}
      onPointerMove={(e) => { if (drag.current) resize(drag.current.size + (at(e) - drag.current.from) * sign) }}
      onPointerUp={() => { drag.current = null }} onPointerCancel={() => { drag.current = null }}
      onDoubleClick={() => setSize(id, null)}
      onKeyDown={(e) => {
        const step = { ArrowLeft: axis === 'x' ? -1 : 0, ArrowRight: axis === 'x' ? 1 : 0, ArrowUp: axis === 'y' ? -1 : 0, ArrowDown: axis === 'y' ? 1 : 0 }[e.key]
        if (!step) return
        e.preventDefault()
        resize(measure() + step * sign * (e.shiftKey ? 64 : 16))
      }}>
      <span className={`absolute ${axis === 'x' ? `inset-y-0 w-2 ${gap ? 'left-0' : '-left-1'}` : 'inset-x-0 -top-1 h-2'}`} />
      <span className={`absolute bg-beam opacity-0 transition-opacity group-hover:opacity-60 group-focus-visible:opacity-100 group-active:opacity-100 ${axis === 'x' ? `inset-y-0 w-0.5 ${gap ? 'left-[3px]' : '-left-px'}` : 'inset-x-0 -top-px h-0.5'}`} />
    </div>
  )
}

/** Two graphs under a view. The whole stack and the line between the graphs can be dragged. */
export function GraphStack({ id, children }: { id: string; children: [ReactNode, ReactNode] }) {
  const height = usePaneSize(id)
  const top = usePaneSize(`${id}.top`)
  return (
    <>
      <Divider id={id} label="Height of the graphs" axis="y" sizes="after" min={100} rest={170} />
      <div className="flex h-60 max-h-[75%] shrink-0 flex-col" style={{ height }}>
        <div className={`grid min-h-0 ${top === undefined ? 'flex-1' : 'max-h-[calc(100%-40px)] shrink-0'}`} style={{ height: top }}>{children[0]}</div>
        <Divider id={`${id}.top`} label="Border between the graphs" axis="y" sizes="before" min={40} rest={40} />
        <div className="grid min-h-0 flex-1">{children[1]}</div>
      </div>
    </>
  )
}
