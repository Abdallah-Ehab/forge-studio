import { memo, useEffect, useRef, useState, type KeyboardEvent, type MouseEvent } from 'react'
import { holeKey, sameStrip, type BoardSize, type BreadboardStep } from '@/lib/breadboard'
import { Icon } from './ui'

const SVG = 'http://www.w3.org/2000/svg'
const ZOOMS = [1, 1.5, 2.2, 3.2]

/** The server draws the plan, for the page to print too, and escapes every name in it. */
const Picture = memo(function Picture({ drawing }: { drawing: string }) {
  return <div className="h-full" dangerouslySetInnerHTML={{ __html: drawing }} />
})

/** The breadboard from above. `upTo` hides the steps after that one; `lit` and `hole` are what the user looks at.
 *  With `fit`, all of it is in view at first, however low the pane is. */
export function BreadboardDrawing({ drawing, steps, size, upTo = null, lit = null, hole = null, fit = false, onStep, onHole }: {
  drawing: string; steps: BreadboardStep[]; size: BoardSize; upTo?: number | null; lit?: number | null; hole?: string | null; fit?: boolean
  onStep: (step: number | null) => void; onHole?: (key: string) => void
}) {
  const box = useRef<HTMLDivElement>(null)
  const [zoom, setZoom] = useState(0)

  useEffect(() => {
    const svg = box.current?.querySelector('svg.bb')
    if (!svg) return
    svg.classList.toggle('bb-looking', lit !== null && upTo === null)
    svg.querySelectorAll('[data-step]').forEach((item) => {
      const n = Number(item.getAttribute('data-step'))
      item.classList.toggle('bb-lit', n === lit)
      item.classList.toggle('bb-later', upTo !== null && n > upTo)
    })
    svg.querySelector('.bb-lights')?.remove()
    const near = hole ? sameStrip(hole, size) : null
    const mine = new Set(lit !== null ? steps[lit]?.holes.map(holeKey) : [])
    const lights = document.createElementNS(SVG, 'g')
    lights.setAttribute('class', 'bb-lights')
    svg.querySelectorAll('.bb-hole').forEach((h) => {
      const key = h.getAttribute('data-hole')!
      const kind = key === hole || mine.has(key) ? 'bb-ring' : near?.(key) ? 'bb-near' : null
      if (!kind) return
      const ring = document.createElementNS(SVG, 'circle')
      for (const [name, value] of [['cx', Number(h.getAttribute('x')) + 1.7], ['cy', Number(h.getAttribute('y')) + 1.7], ['r', kind === 'bb-ring' ? 4.4 : 3.4], ['class', kind]] as const) ring.setAttribute(name, String(value))
      lights.append(ring)
    })
    svg.append(lights)
  }, [drawing, steps, size, upTo, lit, hole])

  // When it is larger than the pane, the step must still be in view.
  useEffect(() => {
    if (zoom > 0 && upTo !== null) box.current?.querySelector('.bb-ring')?.scrollIntoView({ block: 'center', inline: 'center' })
  }, [zoom, upTo])

  const find = (target: EventTarget, what: string) => (target as Element).closest?.(`[${what}]`)?.getAttribute(what)
  const click = (e: MouseEvent) => {
    const step = find(e.target, 'data-step')
    const at = find(e.target, 'data-hole')
    if (step) onStep(Number(step))
    else if (at && onHole) onHole(at)
    else onStep(null)
  }
  const key = (e: KeyboardEvent) => {
    const step = find(e.target, 'data-step')
    if (e.key === 'Escape') onStep(null)
    else if (step && (e.key === 'Enter' || e.key === ' ')) onStep(Number(step))
    else return
    e.preventDefault()
  }
  return (
    <div className="relative h-full min-h-0">
      <div ref={box} className="h-full overflow-auto" data-testid="breadboard" onClick={click} onKeyDown={key}>
        <div className={`bb-page mx-auto ${fit ? 'bb-fit' : ''}`} style={{ width: `${ZOOMS[zoom]! * 100}%`, height: fit ? `${ZOOMS[zoom]! * 100}%` : undefined }}><Picture drawing={drawing} /></div>
      </div>
      <div className="absolute bottom-3 right-4 flex gap-1.5">
        <button className="btn" aria-label="Smaller" disabled={zoom === 0} onClick={() => setZoom(zoom - 1)}>−</button>
        <button className="btn" aria-label="Larger" disabled={zoom === ZOOMS.length - 1} onClick={() => setZoom(zoom + 1)}>+</button>
        {zoom > 0 && <button className="btn" onClick={() => setZoom(0)}><Icon name="fit" />Show all</button>}
      </div>
    </div>
  )
}
