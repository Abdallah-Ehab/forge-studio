import { lazy, Suspense, useEffect, useState } from 'react'
import { ParamTable } from '@/components/Inspector'
import { Empty, Icon, Reading } from '@/components/ui'
import { errorText } from '@/lib/api'
import { fmtScalar, parseQuantity } from '@/lib/units'
import { api, useStudio } from '@/state/studio'
import { useUi } from '@/state/ui'
import type { Proposal, Requirement } from '@/types/forge'

const Preview = lazy(() => import('@/components/MiniPreview').then((m) => ({ default: m.GlbPreview })))
const COMPARE = { ge: 'At least', le: 'At most', eq: 'Exactly' } as const

export function latestProposal(all: Record<string, Proposal>, gate: Proposal['gate'], focus: string | null): Proposal | undefined {
  const list = Object.values(all).filter((p) => p.gate === gate)
  return list.find((p) => p.id === focus) ?? list.at(-1)
}

export function RequirementsView() {
  const requirements = useStudio((s) => s.view.requirements)
  const proposals = useStudio((s) => s.view.proposals)
  const focus = useUi((s) => s.focusProposal)
  const concept = latestProposal(proposals, 'G1', focus)
  if (!requirements.length && !concept) return <Empty title="No requirements yet">The agent turns your description into measurable requirements first. You can edit them here.</Empty>
  return (
    <div className="h-full space-y-8 overflow-y-auto px-6 py-5">
      <Table requirements={requirements} />
      {concept && <Concepts p={concept} />}
    </div>
  )
}

/** Why editing is off, or null when the server would accept an edit. */
function useLock(): string | null {
  const project = useStudio((s) => s.view.project)
  const pending = useStudio((s) => s.view.pending)
  const replay = useStudio((s) => s.replay)
  if (replay) return 'This is a replay.'
  if (pending) return 'Requirements are locked while an approval is waiting. Request changes to edit them.'
  if (project && !['INTAKE', 'REQUIREMENTS', 'CONCEPT'].includes(project.stage)) return 'Requirements are locked because the concept is approved. To change them, reopen Concept at the top.'
  return null
}

function Table({ requirements }: { requirements: Requirement[] }) {
  const projectId = useStudio((s) => s.projectId)
  const lock = useLock()
  const [draft, setDraft] = useState<Requirement[] | null>(null)
  /** The list the draft was made from, to notice when the agent changes it meanwhile. */
  const [from, setFrom] = useState(requirements)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  useEffect(() => { if (lock) setDraft(null) }, [lock])
  const rows = draft ?? requirements
  const patch = (i: number, p: Partial<Requirement>) => setDraft(rows.map((r, j) => (j === i ? { ...r, ...p } : r)))
  const save = async () => {
    setBusy(true)
    try {
      await api.callTool(projectId!, 'requirements_set', { requirements: rows })
      setDraft(null)
      setError(null)
    } catch (e) { setError(errorText(e, 'The requirements weren’t saved.')) }
    setBusy(false)
  }
  const add = () => {
    let n = rows.length + 1
    while (rows.some((r) => r.id === `R${n}`)) n++
    setDraft([...rows, { id: `R${n}`, text: '', category: 'functional', metric: null, target: null, comparator: 'ge', tolerance: null, priority: 'must', source: 'user', tags: [] }])
  }
  return (
    <section>
      <div className="flex flex-wrap items-center gap-3">
        <h2 className="text-lg font-semibold">Requirements</h2>
        {draft ? (
          <>
            <button className="btn btn-main" disabled={busy || rows.some((r) => !r.text.trim())} onClick={() => void save()}>Save requirements</button>
            <button className="btn" disabled={busy} onClick={() => { setDraft(null); setError(null) }}>Discard edits</button>
          </>
        ) : !lock && <button className="btn" onClick={() => { setFrom(requirements); setDraft(requirements) }}>Edit</button>}
        {lock && <p className="text-sm text-soft">{lock}</p>}
      </div>
      {error && <p role="alert" className="mt-2 text-sm text-bad">{error}</p>}
      {draft && !busy && from !== requirements && <p role="status" className="mt-2 text-sm text-warn">The agent changed the requirements while you were editing. Saving replaces its version with yours.</p>}
      <table className="mt-3 w-full border-collapse text-sm">
        <thead className="text-left text-soft">
          <tr className="border-b border-edge2"><th className="py-1.5 pr-3 font-medium">Requirement</th><th className="w-52 pr-3 font-medium">Target</th><th className="w-28 pr-3 font-medium">Priority</th><th className="w-28 font-medium">From</th>{draft && <th className="w-8"><span className="sr-only">Remove</span></th>}</tr>
        </thead>
        <tbody>
          {rows.map((r, i) => (
            <tr key={r.id} className="border-b border-edge align-top">
              <td className="py-2 pr-3 text-base">{draft ? <input aria-label={`Requirement ${r.id}`} className="field" value={r.text} onChange={(e) => patch(i, { text: e.target.value })} /> : r.text}</td>
              <td className="py-2 pr-3">{draft
                ? <TargetInput r={r} onChange={(p) => patch(i, p)} />
                : r.target === null ? <span className="text-dim">None</span> : <>{r.comparator !== 'eq' && <span className="text-soft">{COMPARE[r.comparator]} </span>}<Reading v={r.target} /></>}</td>
              <td className="py-2 pr-3">{draft
                ? <select aria-label={`Priority of ${r.id}`} className="field" value={r.priority} onChange={(e) => patch(i, { priority: e.target.value as Requirement['priority'] })}><option value="must">Must</option><option value="should">Should</option><option value="could">Could</option></select>
                : { must: 'Must', should: 'Should', could: 'Could' }[r.priority]}</td>
              <td className="py-2 text-soft">{r.source === 'user' ? 'You' : 'Agent'}</td>
              {draft && <td className="py-2"><button aria-label={`Remove ${r.id}`} className="btn px-2" onClick={() => setDraft(rows.filter((_, j) => j !== i))}><Icon name="cross" size={13} /></button></td>}
            </tr>
          ))}
        </tbody>
      </table>
      {draft && <button className="btn mt-3" onClick={add}>Add requirement</button>}
    </section>
  )
}

function TargetInput({ r, onChange }: { r: Requirement; onChange: (p: Partial<Requirement>) => void }) {
  const [text, setText] = useState(r.target === null ? '' : fmtScalar(r.target))
  return (
    <div className="flex gap-1">
      <select aria-label={`Comparison for ${r.id}`} className="field w-24 shrink-0" value={r.comparator} onChange={(e) => onChange({ comparator: e.target.value as Requirement['comparator'] })}>
        <option value="ge">At least</option><option value="le">At most</option><option value="eq">Exactly</option>
      </select>
      <input aria-label={`Target of ${r.id}`} className="field font-read text-xs" value={text} placeholder="300 g"
        onChange={(e) => {
          const t = e.target.value
          setText(t)
          onChange({ target: t.trim() === '' ? null : (parseQuantity(t) ?? (Number.isFinite(Number(t)) ? Number(t) : t.trim())) })
        }} />
    </div>
  )
}

function Concepts({ p }: { p: Proposal }) {
  const decisions = useStudio((s) => s.view.decisions)
  const chosen = decisions.findLast((d) => d.proposal_id === p.id && d.decision === 'approve')?.option_id
  return (
    <section>
      <h2 className="text-lg font-semibold">{p.title}</h2>
      <p className="mt-1 max-w-prose text-soft">{p.summary}</p>
      <div className="mt-4 grid gap-x-8 gap-y-6 [grid-template-columns:repeat(auto-fit,minmax(280px,1fr))]">
        {p.options.map((o) => (
          <article key={o.id} data-testid="concept-card" className={`border-t-2 pt-3 ${chosen === o.id ? 'border-good' : 'border-edge2'}`}>
            {o.preview_path && <div className="mb-3 h-44"><Suspense><Preview path={o.preview_path} /></Suspense></div>}
            <OptionHead title={o.title} chosen={chosen === o.id} recommended={!chosen && p.recommended_option_id === o.id} />
            <p className="text-soft">{o.summary}</p>
            <ProsCons pros={o.pros} cons={o.cons} />
            <ParamTable params={{ ...o.params, ...o.metrics }} />
          </article>
        ))}
      </div>
    </section>
  )
}

export function OptionHead({ title, chosen, recommended }: { title: string; chosen: boolean; recommended: boolean }) {
  return (
    <div className="flex items-baseline justify-between gap-3">
      <h3 className="text-base font-semibold">{title}</h3>
      {chosen ? <span className="flex shrink-0 items-center gap-1 text-sm text-good"><Icon name="check" size={14} />Your choice</span>
        : recommended && <span className="shrink-0 text-sm text-soft">Recommended</span>}
    </div>
  )
}

export function ProsCons({ pros, cons }: { pros: string[]; cons: string[] }) {
  return (
    <ul className="my-2 space-y-0.5 text-sm">
      {pros.map((x) => <li key={x} className="flex gap-2"><span aria-label="Advantage" className="w-2 text-good">+</span>{x}</li>)}
      {cons.map((x) => <li key={x} className="flex gap-2"><span aria-label="Drawback" className="w-2 text-warn">−</span>{x}</li>)}
    </ul>
  )
}
