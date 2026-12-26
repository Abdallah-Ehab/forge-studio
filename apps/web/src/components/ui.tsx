import { useEffect, useId, useLayoutEffect, useRef, useState, type ReactNode } from 'react'
import { fmtScalar, prettyUnit, isQuantity } from '@/lib/units'
import type { Scalar, SimRun } from '@/types/forge'

export function Icon({ name, size = 16, className = '' }: { name: keyof typeof ICONS; size?: number; className?: string }) {
  return (
    <svg width={size} height={size} viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" className={`shrink-0 ${className}`} aria-hidden>
      <path d={ICONS[name]} />
    </svg>
  )
}
const ICONS = {
  battery: 'M1.8 5h10.4v6H1.8zM14.2 7v2M4.4 7.2v1.6M7 7.2v1.6',
  mute: 'M2.5 6v4h2.6L8.5 13V3L5.1 6H2.5zM11 6.2l3 3.6M14 6.2l-3 3.6', loud: 'M2.5 6v4h2.6L8.5 13V3L5.1 6H2.5zM10.8 5.8a3 3 0 010 4.4M12.6 4a5.6 5.6 0 010 8',
  check: 'M3 8.5l3.2 3.2L13 4.8', cross: 'M4 4l8 8M12 4l-8 8', warn: 'M8 2.5L14.2 13H1.8L8 2.5zM8 6.5v3M8 11.4v.1',
  play: 'M5 3.2v9.6L12.5 8 5 3.2z', pause: 'M5.5 3.5v9M10.5 3.5v9', back: 'M10.5 3.5L6 8l4.5 4.5M4 3.5v9', next: 'M5.5 3.5L10 8l-4.5 4.5M12 3.5v9',
  loop: 'M3 8a5 5 0 018.7-3.4L13 6M13 3v3h-3M13 8a5 5 0 01-8.7 3.4L3 10M3 13v-3h3', fit: 'M2.5 6V2.5H6M10 2.5h3.5V6M13.5 10v3.5H10M6 13.5H2.5V10',
  eye: 'M1.5 8S4 3.5 8 3.5 14.5 8 14.5 8 12 12.5 8 12.5 1.5 8 1.5 8zM8 9.8a1.8 1.8 0 100-3.6 1.8 1.8 0 000 3.6z',
  undo: 'M3 6.5h6.5a3.5 3.5 0 010 7H6M5.8 3.5L3 6.5l2.8 3', redo: 'M13 6.5H6.5a3.5 3.5 0 000 7H10M10.2 3.5L13 6.5l-2.8 3',
  cut: 'M5.2 10.4L13 3M5.2 5.6L13 13M3.8 6.2a1.7 1.7 0 100-3.4 1.7 1.7 0 000 3.4zM3.8 13.2a1.7 1.7 0 100-3.4 1.7 1.7 0 000 3.4z', turn: 'M13 8a5 5 0 11-1.5-3.6L13 6M13 2.8V6H9.8',
  ground: 'M8 2v6M2.5 8h11M4.8 11h6.4M7 14h2',
  bin: 'M3 4.5h10M6.5 4.5v-2h3v2M4.5 4.5l.6 9h5.8l.6-9',
  download: 'M8 2.5v7.5M4.8 7L8 10.2 11.2 7M3 13.5h10',
  camera: 'M2.5 5h2.7l1.3-2h3l1.3 2h2.7v8h-11zM8 6.7a2.2 2.2 0 100 4.4 2.2 2.2 0 000-4.4z',
  upload: 'M8 10.2V2.7M4.8 5.7L8 2.5l3.2 3.2M3 13.5h10',
  send: 'M2.5 8h10M8.5 4l4 4-4 4', history: 'M2.8 8a5.2 5.2 0 105.2-5.2c-2 0-3.7 1.1-4.6 2.7M3 2.8v2.9h2.9M8 5.2V8l2 1.4',
} as const

/** A button with a small panel. The browser closes it on Escape or a click elsewhere. */
export function Menu({ label, name, children }: { label: ReactNode; name: string; children: ReactNode }) {
  const id = useId()
  const button = useRef<HTMLButtonElement>(null)
  const panel = useRef<HTMLDivElement>(null)
  const [open, setOpen] = useState(false)
  useLayoutEffect(() => { // once its content is there, so its height is known
    if (!open) return
    const at = button.current!.getBoundingClientRect()
    const own = panel.current!.getBoundingClientRect()
    panel.current!.style.left = `${Math.max(8, Math.min(at.left, innerWidth - own.width - 8))}px`
    panel.current!.style.top = `${at.bottom + 4 + own.height < innerHeight ? at.bottom + 4 : Math.max(8, at.top - own.height - 4)}px`
  }, [open])
  return (
    <>
      <button ref={button} popoverTarget={id} aria-label={name} aria-expanded={open} className="rounded border border-edge2 bg-raised px-1.5 text-xs leading-5 hover:border-dim">{label}</button>
      <div ref={panel} id={id} popover="auto" role="dialog" aria-label={name} className="fixed inset-auto m-0 max-h-[60vh] w-64 overflow-y-auto rounded border border-edge2 bg-panel p-3 text-sm text-ink shadow-xl"
        onToggle={(e) => setOpen(e.newState === 'open')}>{open && children}</div>
    </>
  )
}

export function VerdictMark({ run }: { run: Pick<SimRun, 'status' | 'verdict'> }) {
  if (run.status === 'running') return <span className="busy inline-block size-2.5 rounded-full bg-live" title="Running" />
  if (run.status === 'cancelled') return <span className="text-dim text-xs">Cancelled</span>
  if (run.status === 'failed' || run.verdict === 'fail') return <Icon name="cross" className="text-bad" />
  if (run.verdict === 'warn') return <Icon name="warn" className="text-warn" />
  return <Icon name="check" className={run.verdict === 'pass' ? 'text-good' : 'text-dim'} />
}

export function verdictText(run: Pick<SimRun, 'status' | 'verdict'>): string {
  if (run.status !== 'completed') return { running: 'Running', failed: 'Did not finish', cancelled: 'Cancelled' }[run.status]
  return run.verdict ? { pass: 'Passed', fail: 'Failed', warn: 'Passed with warnings' }[run.verdict] : 'Done'
}

/** A physical value: number in the readout face, unit quieter beside it. */
export function Reading({ v, className = '' }: { v: Scalar | null | undefined; className?: string }) {
  if (v === null || v === undefined) return <span className="text-dim">Not measured</span>
  if (!isQuantity(v)) return <span className={typeof v === 'number' ? `font-read text-[0.92em] ${className}` : className}>{fmtScalar(v)}</span>
  const n = Number(v.value.toPrecision(4))
  const u = prettyUnit(v.unit)
  return <span className={`whitespace-nowrap ${className}`}><span className="font-read text-[0.92em]">{n}</span>{u.startsWith('°') ? '' : ' '}<span className="text-soft">{u}</span></span>
}

export function Empty({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div className="graticule grid h-full place-items-center p-8">
      <div className="max-w-md px-6 py-4 text-center">
        <p className="text-lg font-semibold">{title}</p>
        <div className="mt-1 text-soft">{children}</div>
      </div>
    </div>
  )
}

export function Segmented<T extends string | number>({ label, value, options, onChange, small = false }: {
  label: string; value: T; options: readonly { value: T; label: string }[]; onChange: (v: T) => void; small?: boolean
}) {
  return (
    <div role="radiogroup" aria-label={label} className="inline-flex overflow-hidden rounded border border-edge2">
      {options.map((o) => (
        <button type="button" key={o.value} role="radio" aria-checked={o.value === value} onClick={() => onChange(o.value)}
          className={`min-h-7 whitespace-nowrap ${small ? 'flex-1 px-1.5 text-xs' : 'px-2.5 text-sm'} ${o.value === value ? 'chosen font-semibold' : 'bg-raised text-soft hover:text-ink'}`}>
          {o.label}
        </button>
      ))}
    </div>
  )
}

/** Calls `draw` on resize with the element's size, so canvases match device pixels. */
export function useResize(fn: (w: number, h: number) => void) {
  const ref = useRef<HTMLDivElement>(null)
  const cb = useRef(fn)
  useEffect(() => { cb.current = fn })
  useEffect(() => {
    const el = ref.current
    if (!el) return
    const o = new ResizeObserver(() => cb.current(el.clientWidth, el.clientHeight))
    o.observe(el)
    return () => o.disconnect()
  }, [])
  return ref
}
