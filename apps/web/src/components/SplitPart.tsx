import { useState } from 'react'
import { errorText } from '@/lib/api'
import type { PartPrint } from '@/lib/print'
import { api, useStudio } from '@/state/studio'

interface Plan { text: string; pieces: { size: number[]; fits: boolean }[]; locked: { reason: string } | null; notes: string[] }

/** For a part that is too large: show how it would be split, then do it. For a piece: put the part back together. */
export function SplitPart({ p, busy }: { p: PartPrint; busy: boolean }) {
  const projectId = useStudio((s) => s.projectId)
  const [plan, setPlan] = useState<Plan | null>(null)
  const [state, setState] = useState<'idle' | 'planning' | 'working'>('idle')
  const [error, setError] = useState<string | null>(null)
  const large = p.checks.some((c) => c.id === 'bed' && c.status === 'problem')
  if (!projectId || (!large && !p.piece_of)) return null
  const run = async (tool: string, now: 'planning' | 'working', fallback: string, done?: (out: unknown) => void) => {
    setState(now)
    setError(null)
    try { const out = await api.callTool(projectId, tool, { part_id: p.part_id }); setPlan(null); done?.(out) }
    catch (e) { setError(errorText(e, fallback)) }
    setState('idle')
  }
  const off = busy || state !== 'idle'
  return (
    <div className="mt-2 text-sm">
      <div className="flex flex-wrap items-center gap-2">
        {large && !plan && <button className="btn btn-main" disabled={off} onClick={() => void run('print_plan_split', 'planning', 'Forge found no way to split it.', (out) => setPlan(out as Plan))}>
          {state === 'planning' ? 'Looking for good places to cut…' : 'Split it into pieces…'}</button>}
        {p.piece_of && <button className="btn" disabled={off} onClick={() => void run('print_join_part', 'working', 'It wasn’t put back together.')}>
          {state === 'working' && !plan ? 'Working…' : `Put ${p.piece_of} back together`}</button>}
      </div>
      {plan && (
        <section aria-label={`Split ${p.name}`} className="mt-1 rounded border border-beam px-3 py-2.5">
          <p>{plan.text}</p>
          <ul className="mt-1 text-soft">{plan.pieces.map((x, i) => <li key={i}>Piece {i + 1}: <span className="font-read">{x.size.map((v) => Number(v.toFixed(1))).join(' × ')} mm</span>, {x.fits ? 'fits the printer' : 'still too large'}</li>)}</ul>
          <ul className="mt-1.5 list-disc pl-5 text-soft">{plan.notes.map((n) => <li key={n}>{n}</li>)}<li>Checks and simulations made before no longer count.</li></ul>
          {plan.locked && <p className="mt-2 text-warn">{plan.locked.reason}</p>}
          <div className="mt-2 flex gap-2">
            {!plan.locked && <button className="btn btn-main" disabled={off} onClick={() => void run('print_split_part', 'working', 'The part wasn’t split.')}>{state === 'working' ? 'Splitting…' : 'Split it like this'}</button>}
            <button className="btn" disabled={off} onClick={() => setPlan(null)}>Cancel</button>
          </div>
        </section>
      )}
      {error && <p role="alert" className="mt-1.5 text-bad">{error}</p>}
    </div>
  )
}
