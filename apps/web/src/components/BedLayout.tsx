import { useState } from 'react'
import { errorText } from '@/lib/api'
import { download, type BedPlan } from '@/lib/print'
import { api } from '@/state/studio'
import { Icon } from './ui'

/** Lays the ticked parts out on the printer's bed, and offers a file per bed for the slicer. The page gives it a new
 * `key` whenever the parts or choices change, so that an old layout is never shown. */
export function BedLayout({ projectId, parts, ready }: { projectId: string; parts: string[]; ready: boolean }) {
  const [plan, setPlan] = useState<BedPlan | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const arrange = async () => {
    setBusy(true)
    try { setPlan((await api.callTool(projectId, 'print_arrange_beds', { part_ids: parts })) as BedPlan); setError(null) }
    catch (e) { setError(errorText(e, 'The parts couldn’t be arranged.')) }
    setBusy(false)
  }
  return (
    <section aria-label="On the bed">
      <h2 className="text-lg font-semibold">On the bed</h2>
      {!plan && (
        <>
          <p className="mt-0.5 text-sm text-soft">Forge can turn the ticked parts and place them next to each other. You get one file for each print, to open in your slicer.</p>
          <button className="btn mt-2" disabled={busy || !ready || !parts.length} onClick={() => void arrange()}>{busy ? 'Arranging…' : 'Arrange the ticked parts'}</button>
          {!ready && <p className="mt-1.5 text-sm text-soft">Choose a printer and a material first.</p>}
        </>
      )}
      {error && <p role="alert" className="mt-1.5 text-sm text-bad">{error}</p>}
      {plan && (
        <>
          <ul className="mt-2 flex flex-wrap gap-4">
            {plan.beds.map((bed, n) => {
              const [w, h] = [plan.bed_x.value, plan.bed_y.value]
              const names = [...new Set(bed.parts.map((p) => p.name))].map((name) => ({ name, count: bed.parts.filter((p) => p.name === name).length }))
              return (
                <li key={bed.path} data-testid="bed" className="w-72 rounded border border-edge bg-panel p-3 text-sm">
                  <div className="flex items-center gap-2"><b className="font-semibold">Print {n + 1}</b><span className="text-soft">{bed.material}</span>
                    <button className="btn ml-auto" aria-label={`Download print ${n + 1} as 3MF`} onClick={() => download(projectId, bed.path)}><Icon name="download" />3MF</button></div>
                  <svg viewBox={`-2 -2 ${w + 4} ${h + 4}`} className="mt-2 w-full" role="img" aria-label={`Print ${n + 1} from above: ${names.map((x) => `${x.count} × ${x.name}`).join(', ')}`}>
                    <rect width={w} height={h} rx={3} className="fill-screen stroke-edge2" strokeWidth={1} vectorEffect="non-scaling-stroke" />
                    {bed.parts.map((p, i) => (
                      <polygon key={i} points={p.outline.map(([x, y]) => `${x},${h - y}`).join(' ')} className="fill-beam/25 stroke-beam" vectorEffect="non-scaling-stroke"><title>{p.name}</title></polygon>
                    ))}
                  </svg>
                  <p className="mt-1.5 text-soft">{names.map((x) => (x.count > 1 ? `${x.count} × ${x.name}` : x.name)).join(', ')}</p>
                </li>
              )
            })}
          </ul>
          <p className="mt-2 text-sm text-soft">Seen from above, with the front of the printer at the bottom.</p>
          {plan.left_out.length > 0 && <ul className="mt-1.5 list-disc pl-5 text-sm text-warn">{plan.left_out.map((x) => <li key={x}>{x}</li>)}</ul>}
          <ul className="mt-1.5 list-disc pl-5 text-sm text-soft">{plan.notes.map((x) => <li key={x}>{x}</li>)}</ul>
        </>
      )}
    </section>
  )
}
