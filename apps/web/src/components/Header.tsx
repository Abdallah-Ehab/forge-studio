import { useRef, useState } from 'react'
import { errorText } from '@/lib/api'
import { GATE, phasesOf } from '@/lib/labels'
import { setEffects, useEffects, useMoment, type Effects } from '@/lib/effects'
import { api, closeProject, seekReplay, startReplay, stopReplay, toggleReplay, useStudio } from '@/state/studio'
import type { Gate } from '@/types/forge'
import { Download } from './Download'
import { Icon } from './ui'

export function Header({ mock }: { mock: boolean }) {
  const project = useStudio((s) => s.view.project)
  const conn = useStudio((s) => s.conn)
  const seq = useStudio((s) => s.view.lastSeq)
  const effects = useEffects()
  return (
    <header className="flex min-h-12 items-center gap-6 px-4">
      <div className="flex min-w-0 items-baseline gap-3">
        {mock ? <span className="font-read text-lg font-bold">Forge</span>
          : <button onClick={() => { closeProject(); history.replaceState(null, '', '/') }} className="font-read text-lg font-bold hover:text-beam" title="All projects">Forge</button>}
        <h1 className="truncate text-soft">{project?.name}</h1>
        {mock && <span className="shrink-0 rounded border border-edge2 px-1.5 text-xs whitespace-nowrap text-soft">Demo recording, not real parts</span>}
      </div>
      <Phases />
      <div className="ml-auto flex shrink-0 items-center gap-3">
        {!mock && project && <Download />}
        <select aria-label="Effects" title="How much moves on the screen" className="field w-auto py-1" value={effects} onChange={(e) => setEffects(e.target.value as Effects)}>
          <option value="full">Full effects</option><option value="few">Few effects</option><option value="none">No effects</option>
        </select>
        <Replay />
        <span data-testid="connection" data-state={conn} data-seq={seq} className="flex items-center gap-1.5 text-sm whitespace-nowrap text-soft">
          {conn === 'open' ? <><span className="size-2 rounded-full bg-good" />Live</>
            : conn === 'reconnecting' ? <><span className="busy size-2 rounded-full bg-warn" />Reconnecting…</>
            : conn === 'connecting' ? 'Connecting…' : 'Not connected'}
        </span>
      </div>
    </header>
  )
}

/** When the newest live approval happened. */
export const useApproved = (): number | undefined => useStudio((s) => {
  const times = Object.entries(s.view.fresh).flatMap(([key, t]) => (key.startsWith('approved:') ? [t] : []))
  return times.length ? Math.max(...times) : undefined
})

function Phases() {
  const project = useStudio((s) => s.view.project)
  const pending = useStudio((s) => s.view.pending)
  const replaying = useStudio((s) => s.replay !== null)
  const [reopening, setReopening] = useState<Gate | null>(null)
  const lit = useMoment(useApproved())
  if (!project) return null
  const phases = phasesOf(project.kind)
  const current = pending ? phases.findIndex((p) => p.gate === pending.gate) : phases.findIndex((p) => p.stages.includes(project.stage))
  return (
    <>
      <ol aria-label="Progress" className="hidden min-w-0 items-center lg:flex">
        {phases.map((p, i) => {
          const done = !!p.gate && !!project.approved_gates[p.gate]
          const stale = p.stages.some((s) => project.stale_stages.includes(s))
          const now = i === current
          return (
            <li key={p.label} aria-current={now ? 'step' : undefined} className={`flex items-center text-sm whitespace-nowrap ${now && lit ? 'stage-lit' : ''}`}>
              {i > 0 && <span className={`mx-2 h-px w-5 ${done || now ? 'bg-beam' : 'bg-edge2'}`} />}
              <button disabled={!done || replaying} onClick={() => setReopening(p.gate)} title={done && !replaying ? 'Approved. Select to reopen this stage.' : undefined}
                className={`flex items-center gap-1.5 disabled:cursor-default ${now ? 'font-semibold' : done ? 'enabled:underline enabled:decoration-edge2 enabled:decoration-dotted enabled:underline-offset-4 enabled:hover:decoration-ink' : 'text-dim'}`}>
                {done && <Icon name="check" size={14} className="text-good" />}
                {now && pending && <span className="busy size-2 rounded-full bg-live" />}
                {p.label}{now && pending && <span className="font-normal text-live">needs you</span>}
                {stale && <span className="font-normal text-warn">out of date</span>}
              </button>
            </li>
          )
        })}
      </ol>
      {reopening && <Reopen gate={reopening} onClose={() => setReopening(null)} />}
    </>
  )
}

export function Reopen({ gate, onClose, onDone }: { gate: Gate; onClose: () => void; onDone?: () => void }) {
  const projectId = useStudio((s) => s.projectId)
  const [text, setText] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const opened = useRef(false)
  const submit = async () => {
    setBusy(true)
    try { await api.reopen(projectId!, gate, text.trim()); onDone?.(); onClose() }
    catch (e) { setError(errorText(e, 'The stage wasn’t reopened.')); setBusy(false) }
  }
  return (
    <dialog ref={(d) => { if (d && !opened.current) { opened.current = true; d.showModal() } }} onClose={onClose} aria-labelledby="reopen-title"
      className="m-auto w-full max-w-md rounded border border-edge2 bg-panel p-5 text-ink backdrop:bg-black/60">
      <form onSubmit={(e) => { e.preventDefault(); void submit() }}>
        <h2 id="reopen-title" className="text-lg font-semibold">Reopen {GATE[gate].toLowerCase()}?</h2>
        <p className="mt-1 text-sm text-soft">You’ll need to approve this stage again. Everything made after it is kept, but marked out of date.</p>
        <label className="mt-3 block text-sm" htmlFor="reopen-why">What should change? (optional)</label>
        <textarea id="reopen-why" rows={2} className="field mt-1" value={text} onChange={(e) => setText(e.target.value)} />
        {error && <p role="alert" className="mt-2 text-sm text-bad">{error}</p>}
        <div className="mt-3 flex gap-2"><button className="btn btn-main" disabled={busy}>Reopen {GATE[gate].toLowerCase()}</button><button type="button" className="btn" onClick={onClose}>Cancel</button></div>
      </form>
    </dialog>
  )
}

function Replay() {
  const replay = useStudio((s) => s.replay)
  const any = useStudio((s) => s.live.lastSeq > 0)
  if (!replay) return <button className="btn" disabled={!any} onClick={startReplay}><Icon name="history" />Replay session</button>
  return (
    <div className="flex items-center gap-2" data-testid="replay">
      <button className="btn px-2" aria-label={replay.playing ? 'Pause replay' : 'Continue replay'} onClick={toggleReplay}><Icon name={replay.playing ? 'pause' : 'play'} /></button>
      <input type="range" aria-label="Replay position" className="w-32 accent-beam" min={0} max={replay.total} value={replay.index} onChange={(e) => seekReplay(Number(e.target.value))} />
      <button className="btn" onClick={stopReplay}>Back to live</button>
    </div>
  )
}
