import { lazy, Suspense, useState } from 'react'
import { Derivation, ParamTable } from '@/components/Inspector'
import { Empty, VerdictMark } from '@/components/ui'
import { TRACES } from '@/lib/colors'
import { humanize } from '@/lib/labels'
import { useStudio } from '@/state/studio'
import { useUi } from '@/state/ui'
import type { ProposalOption } from '@/types/forge'
import { latestProposal, OptionHead, ProsCons } from './RequirementsView'

const Preview = lazy(() => import('@/components/MiniPreview').then((m) => ({ default: m.MechanismPreview })))

export function MechanismView() {
  const proposals = useStudio((s) => s.view.proposals)
  const runs = useStudio((s) => s.view.runs)
  const decisions = useStudio((s) => s.view.decisions)
  const focus = useUi((s) => s.focusProposal)
  const [hover, setHover] = useState<string | null>(null)
  const p = latestProposal(proposals, 'G3', focus)
  if (!p) return <Empty title="No mechanism options yet">After you approve the circuit, the agent compares ways to drive each axis here.</Empty>
  const chosen = decisions.findLast((d) => d.proposal_id === p.id && d.decision === 'approve')?.option_id
  const calcs = p.evidence_run_ids.flatMap((id) => runs[id] ?? []).filter((r) => r.run.derivation.length)
  const scored = p.options.filter((o) => Object.keys(o.scores).length > 2).slice(0, TRACES.length)
  return (
    <div className="h-full space-y-7 overflow-y-auto px-6 py-5">
      <div className="grid items-start gap-8 @[850px]:grid-cols-[1fr_auto]">
        <div>
          <h2 className="text-xl font-semibold">{p.title}</h2>
          <p className="mt-1 max-w-prose text-soft">{p.summary}</p>
          {calcs.map(({ run }) => (
            <details key={run.id} className="mt-4" open data-testid="derivation">
              <summary className="font-semibold"><span className="inline-flex items-center gap-2">{run.title}<VerdictMark run={run} /></span></summary>
              <div className="mt-2"><Derivation run={run} /></div>
              {run.assumptions.length > 0 && <p className="mt-2 text-sm text-soft">Assumes: {run.assumptions.map((a) => a.replace(/\.$/, '')).join('; ')}.</p>}
            </details>
          ))}
        </div>
        {scored.length > 0 && <Radar options={scored} hover={hover} onHover={setHover} />}
      </div>
      <div className="grid gap-x-7 gap-y-6 [grid-template-columns:repeat(auto-fit,minmax(240px,1fr))]">
        {p.options.map((o) => (
          <article key={o.id} data-testid="tradeoff-card" onPointerEnter={() => setHover(o.id)} onPointerLeave={() => setHover(null)}
            className={`border-t-2 pt-3 ${chosen === o.id ? 'border-good' : 'border-edge2'}`}>
            <div className="mb-2 h-32"><Suspense><Preview option={o} /></Suspense></div>
            <OptionHead title={o.title} chosen={chosen === o.id} recommended={!chosen && p.recommended_option_id === o.id} />
            <p className="text-sm text-soft">{o.summary}</p>
            <ProsCons pros={o.pros} cons={o.cons} />
            <ParamTable params={{ ...o.params, ...o.metrics }} />
          </article>
        ))}
      </div>
    </div>
  )
}

/** Trade-off profile, 0 (worst) to 10 (best) on every axis. The table under it carries the same numbers. */
function Radar({ options, hover, onHover }: { options: ProposalOption[]; hover: string | null; onHover: (id: string | null) => void }) {
  const axes = [...new Set(options.flatMap((o) => Object.keys(o.scores)))]
  const R = 105
  const at = (i: number, v: number): [number, number] => {
    const a = (2 * Math.PI * i) / axes.length - Math.PI / 2
    return [Math.cos(a) * R * (v / 10), Math.sin(a) * R * (v / 10)]
  }
  const ring = (v: number) => axes.map((_, i) => at(i, v).join(',')).join(' ')
  return (
    <figure data-testid="radar" className="w-[430px]">
      <svg viewBox="-209 -135 418 270" className="mx-auto w-[430px]" role="img" aria-label="Trade-off profile per option, values in the table below">
        {[2.5, 5, 7.5, 10].map((v) => <polygon key={v} points={ring(v)} fill="none" stroke="#12303d" />)}
        {axes.map((a, i) => {
          const [x, y] = at(i, 10)
          const [lx, ly] = at(i, 11.4)
          return <g key={a}><line x2={x} y2={y} stroke="#12303d" /><text x={lx} y={ly + 4} fontSize={12} fill="#a9c3cd" textAnchor={Math.abs(lx) < 8 ? 'middle' : lx > 0 ? 'start' : 'end'}>{humanize(a)}</text></g>
        })}
        {options.map((o, k) => {
          const dim = hover !== null && hover !== o.id
          return (
            <g key={o.id} opacity={dim ? 0.2 : 1} onPointerEnter={() => onHover(o.id)} onPointerLeave={() => onHover(null)}>
              <polygon points={axes.map((a, i) => at(i, o.scores[a] ?? 0).join(',')).join(' ')} fill={TRACES[k]} fillOpacity={hover === o.id ? 0.22 : 0.07} stroke={TRACES[k]} strokeWidth={2} strokeLinejoin="round" />
              {axes.map((a, i) => { const [x, y] = at(i, o.scores[a] ?? 0); return <circle key={a} cx={x} cy={y} r={4} fill={TRACES[k]} stroke="#061018" strokeWidth={2}><title>{`${o.title}, ${humanize(a)}: ${o.scores[a] ?? 'not scored'}`}</title></circle> })}
            </g>
          )
        })}
      </svg>
      <figcaption>
        {/* One row per score, because the catalog has nine of them. */}
        <table className="w-full table-fixed text-xs">
          <thead><tr className="align-bottom"><td />{options.map((o, k) => (
            <th key={o.id} scope="col" className={`px-1 pb-1 text-right font-normal ${hover === o.id ? 'bg-raised' : ''}`} onPointerEnter={() => onHover(o.id)} onPointerLeave={() => onHover(null)}>
              {o.title}<span className="mt-1 ml-auto block h-0.5 w-6" style={{ background: TRACES[k] }} /></th>))}</tr></thead>
          <tbody>{axes.map((a) => (
            <tr key={a}><th scope="row" className="py-0.5 text-left font-normal text-soft">{humanize(a)}</th>
              {options.map((o) => <td key={o.id} className={`px-1 text-right font-read ${hover === o.id ? 'bg-raised' : ''}`}>{o.scores[a] ?? '–'}</td>)}</tr>))}</tbody>
        </table>
        <p className="mt-1 text-xs text-soft">Scored 0 to 10, higher is better. The scores are judgements, not measurements.</p>
      </figcaption>
    </figure>
  )
}
