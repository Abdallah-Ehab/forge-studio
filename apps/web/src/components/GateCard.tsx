import { useState } from 'react'
import { ApiError } from '@/lib/api'
import { GATE } from '@/lib/labels'
import { api, useStudio } from '@/state/studio'
import { useUi } from '@/state/ui'
import type { Proposal } from '@/types/forge'
import { Icon, VerdictMark, verdictText } from './ui'

/** The approval request. Pinned above the message box, because the agent is stopped until it's answered. */
export function GateCard() {
  const pending = useStudio((s) => s.view.pending)
  const proposal = useStudio((s) => (pending ? s.view.proposals[pending.proposalId] : undefined))
  const replaying = useStudio((s) => s.replay !== null)
  if (!pending || !proposal) return null
  return <Card key={proposal.id} p={proposal} readOnly={replaying} />
}

function Card({ p, readOnly }: { p: Proposal; readOnly: boolean }) {
  const projectId = useStudio((s) => s.projectId)
  const runs = useStudio((s) => s.view.runs)
  const [option, setOption] = useState(p.recommended_option_id ?? p.options[0]!.id)
  const [rejecting, setRejecting] = useState(false)
  const [feedback, setFeedback] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const send = async (decision: 'approve' | 'reject') => {
    if (!projectId) return
    setBusy(true)
    setError(null)
    try {
      await api.decide(projectId, p.gate, decision === 'approve'
        ? { decision, proposal_id: p.id, option_id: option }
        : { decision, proposal_id: p.id, feedback: feedback.trim() })
      // The card closes when the gate.decided event arrives, so it never shows a decision the server didn't record.
    } catch (e) {
      setBusy(false)
      setError(e instanceof ApiError && e.status === 409
        ? 'This proposal was replaced or already decided. Nothing was approved. Wait for the latest version to appear here.'
        : e instanceof Error ? e.message : 'The decision wasn’t saved.')
    }
  }
  const view = () => {
    const tab = p.gate === 'G1' ? 'requirements' : p.gate === 'G2' ? 'schematic' : p.gate === 'G3' ? 'mechanism' : 'cad'
    useUi.getState().set({ focusProposal: p.id })
    useUi.getState().setTab(tab)
  }
  return (
    <section aria-label="Approval needed" data-testid="gate-card" className="max-h-[62%] shrink-0 overflow-y-auto border-t-2 border-live bg-panel px-4 py-3">
      <div className="flex items-baseline justify-between gap-3">
        <h2 className="text-lg leading-tight font-semibold">{p.title}</h2>
        <button onClick={view} className="shrink-0 text-sm text-soft underline underline-offset-3 hover:text-ink">Open</button>
      </div>
      <p className="mt-1 text-sm text-soft">{p.summary}</p>
      {p.options.length > 1 && (
        <fieldset className="mt-2.5">
          <legend className="sr-only">Option to approve</legend>
          {p.options.map((o) => (
            <label key={o.id} className="flex cursor-pointer items-center gap-2.5 py-1 text-sm">
              <input type="radio" name={p.id} checked={option === o.id} onChange={() => setOption(o.id)} className="accent-ink" />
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
