import { memo } from 'react'
import { labelBeside, type Placed } from '@/lib/graph'
import { fmtScalar } from '@/lib/units'
import type { SimCheck } from '@/types/forge'

const LINE = '#c4f0ff'

function Body({ p }: { p: Placed }) {
  const lead = (half: number, inner: number) => <path d={`M${-half} 0H${-inner}M${inner} 0H${half}`} />
  switch (p.kind) {
    case 'resistor': return <>{lead(30, 18)}<path d="M-18 0l3-7 6 14 6-14 6 14 6-14 6 14 3-7" /></>
    case 'capacitor': return <>{lead(30, 4)}<path d="M-4-11V11M4-11V11" strokeWidth={2.4} /></>
    case 'inductor': return <>{lead(30, 18)}<path d="M-18 0a4.5 5 0 019 0a4.5 5 0 019 0a4.5 5 0 019 0a4.5 5 0 019 0" /></>
    case 'diode':
    case 'led': return (
      <>{lead(30, 8)}<path d="M-8-9V9L8 0z" fill="#061018" /><path d="M8-9V9" strokeWidth={2.2} />
        {p.kind === 'led' && <path d="M1-13l5-6M6-19l-4 .6M6-19l-.6 4M8-11l5-6M13-17l-4 .6M13-17l-.6 4" strokeWidth={1.2} />}</>
    )
    case 'motor': return <>{lead(40, 20)}<circle r={20} fill="#061018" /></>
    case 'source': return <>{lead(40, 18)}<circle r={18} fill="#061018" /><path d="M-11 0h5M-8.5-2.5v5M6 0h5" /></>
    case 'switch': return <>{lead(30, 12)}<path d="M-12 0L11-9" className="origin-[-12px_0px] transition-transform duration-150" style={{ transform: p.c.params.active === true ? 'rotate(21.4deg)' : undefined }} /><circle cx={-12} r={2} /><circle cx={12} r={2} /></>
    case 'chip': return <rect x={-p.w / 2} y={-p.h / 2} width={p.w} height={p.h} rx={2} fill="#0b2330" />
  }
}

export const SchematicSymbol = memo(function SchematicSymbol({ p, selected, fresh, checks, operable = false, delay, onSelect }: {
  p: Placed; selected: boolean; fresh: boolean; checks: SimCheck[]; operable?: boolean
  /** While this part draws itself: when this part appears, in seconds. */
  delay?: number
  onSelect: (ref: string) => void
}) {
  const { c, box } = p
  const value = c.value === null ? c.component_id : fmtScalar(c.value)
  const vertical = labelBeside(p)
  const failed = checks.some((k) => !k.passed)
  const side = vertical ? { x: box.x1 + 6, y: p.y - 3, anchor: 'start' as const } : { x: p.x, y: box.y0 - (p.kind === 'led' ? 28 : 20), anchor: 'middle' as const }
  return (
    <g data-ref={c.ref} role="button" tabIndex={0} aria-label={`${c.ref} ${value}`} aria-pressed={operable ? c.params.active === true : undefined} className="cursor-pointer outline-offset-4"
      onClick={(e) => { e.stopPropagation(); onSelect(c.ref) }}
      onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); onSelect(c.ref) } }}>
      <g className={delay !== undefined ? 'part-build' : undefined} style={delay !== undefined ? { animationDelay: `${delay}s`, ['--at' as string]: `${delay}s`, ['--len' as string]: p.kind === 'chip' ? 2 * (p.w + p.h) : 130 } : undefined}>
        {(selected || fresh) && (
          <rect x={box.x0 - 8} y={box.y0 - 8} width={box.x1 - box.x0 + 16} height={box.y1 - box.y0 + 16} rx={4} fill="none"
            className={!selected ? 'halo' : undefined} stroke={selected ? '#e8f3f6' : '#f0cf56'} strokeWidth={selected ? 1.5 : 3} strokeDasharray={selected ? '4 3' : undefined} />
        )}
        {failed && <rect x={box.x0 - 6} y={box.y0 - 6} width={box.x1 - box.x0 + 12} height={box.y1 - box.y0 + 12} rx={5} fill="none" stroke="#ff6b5e" strokeWidth={1.6} className="fault pointer-events-none" />}
        <rect x={box.x0} y={box.y0} width={box.x1 - box.x0} height={box.y1 - box.y0} fill="transparent" />
        {!vertical && <rect x={p.x - 20} y={side.y} width={40} height={box.y0 - side.y} fill="transparent" />}
        {operable && <rect x={box.x0 - 6} y={box.y0 - 2} width={box.x1 - box.x0 + 12} height={box.y1 - box.y0 + 8} rx={8} fill="#4cc3e6" fillOpacity={0.1} stroke="#4cc3e6" strokeOpacity={0.6} strokeWidth={1.2} />}
        <g transform={`translate(${p.x} ${p.y}) rotate(${p.rotation}) scale(${p.mirrored ? -1 : 1} 1)`} fill="none" stroke={LINE} strokeWidth={1.7} strokeLinecap="round" strokeLinejoin="round">
          <g strokeWidth={6} opacity={0.17}><Body p={p} /></g>
          <g className="trace"><Body p={p} /></g>
        </g>
        {p.kind === 'motor' && <text x={p.x} y={p.y + 5.5} textAnchor="middle" fill={LINE} fontSize={16} fontWeight={600}>M</text>}
        {p.kind === 'chip' && p.pins.map((q) => (
          <g key={q.id}>
            <path d={`M${q.x} ${q.y}l${-q.dir.x * 10} ${-q.dir.y * 10}`} stroke={LINE} strokeWidth={1.7} />
            <text x={q.x - q.dir.x * 15} y={q.y - q.dir.y * 15 + 4} fontSize={11} fill="#a9c3cd" fontFamily="B612"
              textAnchor={q.dir.x > 0 ? 'end' : q.dir.x < 0 ? 'start' : 'middle'}>{q.name}</text>
          </g>
        ))}
        <text x={side.x} y={side.y} textAnchor={side.anchor} fontSize={13} fill="#e8f3f6" fontWeight={600}>{c.ref}</text>
        <text x={side.x} y={side.y + 14} textAnchor={side.anchor} fontSize={12} fill="#7f9daa">{value}</text>
        {checks.length > 0 && (
          <g data-testid={`badge-${c.ref}`} transform={`translate(${box.x1 + 2} ${box.y0 - 2})`}>
            <title>{checks.map((k) => `${k.name}: ${k.passed ? 'passed' : 'failed'}`).join('\n')}</title>
            <circle r={9} fill={failed ? '#ff6b5e' : '#62c98a'} stroke="#061018" strokeWidth={2} />
            <path d={failed ? 'M-3-3l6 6M3-3l-6 6' : 'M-4 .5l2.8 2.8L4-3'} stroke="#061018" strokeWidth={2.2} fill="none" strokeLinecap="round" />
          </g>
        )}
      </g>
    </g>
  )
})
