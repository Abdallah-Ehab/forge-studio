import { useMemo } from 'react'
import { TRACES } from '@/lib/colors'
import { seriesOf } from '@/lib/serial'

const [W, H] = [300, 80]
const short = (v: number) => String(Number(v.toPrecision(4)))

/** A graph of the numbers that a program prints, one point for each line. Nothing if it prints words. */
export function SerialGraph({ text }: { text: string }) {
  const found = useMemo(() => seriesOf(text), [text])
  if (!found) return null
  const all = found.rows.flat()
  const [low, high] = [Math.min(...all), Math.max(...all)]
  const room = high - low || Math.abs(high) || 1
  const y = (v: number) => H - 3 - ((v - low + (high === low ? room / 2 : 0)) / room) * (H - 6)
  const last = found.rows.at(-1)!
  return (
    <figure data-testid="serial-graph" className="min-w-0 text-xs">
      <figcaption className="flex flex-wrap gap-x-3">
        {found.names.map((n, i) => <span key={n} className="flex items-center gap-1.5"><span className="h-0.5 w-3" style={{ background: TRACES[i % TRACES.length] }} />{n} <b className="font-read font-normal">{short(last[i]!)}</b></span>)}
      </figcaption>
      <div className="mt-1 flex gap-1.5">
        <svg viewBox={`0 0 ${W} ${H}`} preserveAspectRatio="none" className="screen h-20 w-0 min-w-0 flex-1 rounded border border-edge" role="img" aria-label={`Graph of ${found.names.join(', ')}, from ${short(low)} to ${short(high)}`}>
          {found.names.map((n, i) => (
            <polyline key={n} fill="none" stroke={TRACES[i % TRACES.length]} strokeWidth={1.5} vectorEffect="non-scaling-stroke"
              points={found.rows.map((r, x) => `${((x / (found.rows.length - 1)) * W).toFixed(1)},${y(r[i]!).toFixed(1)}`).join(' ')} />
          ))}
        </svg>
        <div className="flex flex-col justify-between font-read text-soft"><span>{short(high)}</span><span>{short(low)}</span></div>
      </div>
    </figure>
  )
}
