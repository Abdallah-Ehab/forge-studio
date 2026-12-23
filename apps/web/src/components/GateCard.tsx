import { useState } from 'react'
import { ApiError, errorText } from '@/lib/api'
import { GATE, KINDS } from '@/lib/labels'
import { api, useStudio } from '@/state/studio'
import { useUi } from '@/state/ui'
import type { Proposal } from '@/types/forge'
import { Icon, VerdictMark, verdictText } from './ui'

/** The approval request. Pinned above the message box, because the agent is stopped until it's answered. */
export function GateCard() {
  const pending = useStudio((s) => s.view.pending)
  const proposal = useStudio((s) => (pending ? s.view.proposals[pending.proposalId] : undefined))
  const replaying = useStudio((s) => s.replay !== null)
  // Kept outside the card, because the card it concerns closes as soon as the newer state arrives.
  const [stale, setStale] = useState<string | null>(null)
  return (
    <>
      {stale && !replaying && (
        <div role="alert" data-testid="stale-notice" className="flex shrink-0 items-start gap-2 border-t border-bad bg-panel px-4 py-2.5 text-sm">
          <Icon name="warn" className="mt-0.5 text-bad" />
          <p className="flex-1">{stale}</p>
          <button aria-label="Dismiss" className="text-soft hover:text-ink" onClick={() => setStale(null)}><Icon name="cross" size={14} /></button>
        </div>
      )}
      {pending && proposal && <Card key={proposal.id} p={proposal} readOnly={replaying} onSend={() => setStale(null)} onStale={setStale} />}
    </>
  )
}

/** The server names the proposal that is really pending when it refuses a stale one. */
const isStale = (e: unknown): boolean =>
  e instanceof ApiError && e.status === 409 && typeof e.details === 'object' && e.details !== null && 'pending_proposal_id' in e.details

const ONLY = {
  circuit: ['Only a circuit.', 'This project will have no mechanism, 3D parts or motion simulation.'],
  case: ['A circuit in a case.', 'This project will have no motors or motion simulation. Forge checks that the boards fit, that you can reach every connector, switch and knob, and that the lid closes.'],
  mechanical: ['Only 3D parts.', 'This project will have no circuit, motors or motion simulation. Forge measures the 3D model and looks for parts that overlap.'],
}

/** What a smaller project leaves out, before the user approves that, and what nothing checks. */
function Scope({ p }: { p: Proposal }) {
  const approved = useStudio((s) => s.view.project?.kind)
  const requirements = useStudio((s) => s.view.requirements)
  const kind = p.gate === 'G1' ? p.kind : approved
  if (!kind || kind === 'full') return null
  const open = requirements.filter((r) => !r.tags.some((t) => KINDS[kind].checks.includes(t.toLowerCase())))
  return (
    <div data-testid="scope-note" className="mt-2.5 rounded border border-edge2 px-2.5 py-1.5 text-sm">
      {p.gate === 'G1' && <p><b className="font-semibold">{ONLY[kind][0]}</b> {ONLY[kind][1]} You can change this later by reopening Concept.</p>}
      {open.length > 0 && <details className="text-soft"><summary>{open.length === 1 ? '1 requirement that Forge won’t check' : `${open.length} requirements that Forge won’t check`}</summary>
        <ul className="list-disc pl-5">{open.map((r) => <li key={r.id}>{r.text}</li>)}</ul></details>}
    </div>
  )
}

function Card({ p, readOnly, onSend, onStale }: { p: Proposal; readOnly: boolean; onSend: () => void; onStale: (text: string) => void }) {
  const projectId = useStudio((s) => s.projectId)
  const runs = useStudio((s) => s.view.runs)
  const asked = useStudio((s) => s.view.fresh[`ask:${p.id}`])
  const [live] = useState(() => !!asked && Date.now() - asked < 3000)
  const [option, setOption] = useState(p.recommended_option_id ?? p.options[0]!.id)
  const [rejecting, setRejecting] = useState(false)
  const [feedback, setFeedback] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const send = async (decision: 'approve' | 'reject') => {
    if (!projectId) return
    setBusy(true)
    setError(null)
    onSend()
    try {
      await api.decide(projectId, p.gate, decision === 'approve'
        ? { decision, proposal_id: p.id, option_id: option }
        : { decision, proposal_id: p.id, feedback: feedback.trim() })
      // The card closes when the gate.decided event arrives, so it never shows a decision the server didn't record.
    } catch (e) {
      setBusy(false)
      if (isStale(e)) onStale(`Your decision on “${p.title}” wasn’t saved, because that proposal had already been decided or replaced.`)
      else setError(errorText(e, 'The decision wasn’t saved.'))
    }
  }
  const view = () => {
    const tab = p.gate === 'G1' ? 'requirements' : p.gate === 'G2' ? 'circuit' : p.gate === 'G3' ? 'mechanism' : 'cad'
    useUi.getState().set({ focusProposal: p.id, circuitMode: 'design' })
    useUi.getState().setTab(tab)
  }
  return (
    <section aria-label="Approval needed" data-testid="gate-card" className={`relative z-10 max-h-[62%] shrink-0 overflow-y-auto border-t-2 border-live bg-panel px-4 py-3 ${live ? 'ask' : ''}`}>
      <div className="flex items-baseline justify-between gap-3">
        <h2 className="text-lg leading-tight font-semibold">{p.title}</h2>
        <button onClick={view} className="shrink-0 text-sm text-soft underline underline-offset-3 hover:text-ink">Open</button>
      </div>
      <p className="mt-1 text-sm text-soft">{p.summary}</p>
      <Scope p={p} />
      {p.options.length > 1 && (
        <fieldset className="mt-2.5">
          <legend className="sr-only">Option to approve</legend>
          {p.options.map((o) => (
            <label key={o.id} className="flex cursor-pointer items-center gap-2.5 py-1 text-sm">
              <input type="radio" name={p.id} checked={option === o.id} onChange={() => setOption(o.id)} className="accent-beam" />
              <span className="font-medium">{o.title}</span>
              {o.id === p.recommended_option_id && <span className="text-soft">Recommended</span>}
            </label>
          ))}
        </fieldset>
      )}
      {p.evidence_run_ids.length > 0 && (
        <div className="mt-2.5 text-sm">
          <h3 className="font-semibold">Evidence</h3>
          <ul>
            {p.evidence_run_ids.map((id) => {
              const r = runs[id]
              return (
                <li key={id}>
                  <button disabled={!r} onClick={() => r && useUi.getState().openRun(r.run)} className="flex w-full items-center gap-2 rounded py-0.5 text-left hover:bg-raised">
                    {r ? <VerdictMark run={r.run} /> : <Icon name="warn" className="text-warn" />}
                    <span className="truncate underline underline-offset-3">{r?.run.title || id}</span>
                    <span className="ml-auto text-soft">{r ? verdictText(r.run) : 'Not found'}</span>
                  </button>
                </li>
              )
            })}
          </ul>
        </div>
      )}
      {p.assumptions.length > 0 && (
        <details className="mt-2 text-sm text-soft">
          <summary>{p.assumptions.length} {p.assumptions.length === 1 ? 'assumption' : 'assumptions'}</summary>
          <ul className="list-disc pl-5">{p.assumptions.map((a) => <li key={a}>{a}</li>)}</ul>
        </details>
      )}
      {error && <p role="alert" className="mt-2 rounded border border-bad/70 px-2.5 py-1.5 text-sm">{error}</p>}
      {readOnly ? <p className="mt-3 text-sm text-soft">You’re watching a replay. Go back to live to decide.</p> : rejecting ? (
        <form className="mt-3" onSubmit={(e) => { e.preventDefault(); void send('reject') }}>
          <label className="text-sm font-medium" htmlFor="gate-feedback">What should change?</label>
          <textarea id="gate-feedback" autoFocus rows={3} className="field mt-1" value={feedback} onChange={(e) => setFeedback(e.target.value)} />
          <div className="mt-2 flex gap-2">
            <button type="submit" className="btn btn-main" disabled={busy || !feedback.trim()}>Request changes</button>
            <button type="button" className="btn" onClick={() => setRejecting(false)} disabled={busy}>Cancel</button>
          </div>
        </form>
      ) : (
        <div className="mt-3 flex gap-2">
          <button className="btn btn-main flex-1" disabled={busy} onClick={() => void send('approve')}>Approve {GATE[p.gate].toLowerCase()}</button>
          <button className="btn" disabled={busy} onClick={() => setRejecting(true)}>Request changes…</button>
        </div>
      )}
    </section>
  )
}
