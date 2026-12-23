import { useEffect, useState } from 'react'
import { errorText } from '@/lib/api'
import type { Bench, Control } from '@/lib/bench'
import type { CodeFile, CodeRun } from '@/lib/code'
import { api, useStudio } from '@/state/studio'
import { useUi } from '@/state/ui'
import { Icon } from './ui'

const HOLD = 0.3 // seconds that a button stays pressed
const seconds = (value: number) => ({ value, unit: 's' })

/** Runs the code together with the circuit, and says where to watch it. */
export function CodeRunner({ file, onClose }: { file: CodeFile; onClose: () => void }) {
  const projectId = useStudio((s) => s.projectId)
  const circuit = useStudio((s) => s.live.circuit)
  const [buttons, setButtons] = useState<Control[]>([])
  const [length, setLength] = useState('5')
  const [presses, setPresses] = useState<Record<string, string>>({})
  const [busy, setBusy] = useState(false)
  const [done, setDone] = useState<{ text: string; out?: CodeRun; error?: string } | null>(null)
  useEffect(() => {
    let gone = false
    // Buttons and switches of the circuit, to press during the run.
    void api.callTool(projectId!, 'bench_open', {}).then((b) => {
      if (!gone) setButtons((b as Bench).controls.filter((c) => c.kind === 'button' || c.kind === 'switch'))
    }, () => undefined)
    return () => { gone = true }
  }, [projectId, circuit])

  const total = Number(length)
  const wanted = buttons.flatMap((c) => (presses[c.id]?.trim() ? [{ c, at: Number(presses[c.id]) }] : []))
  const wrong = !(total >= 0.01 && total <= 20) ? 'Choose a length from 0.01 to 20 seconds.'
    : wanted.some(({ at }) => !(at > 0 && at < total)) ? `Press during the run, so between 0 and ${total} seconds.` : null

  const run = async () => {
    setBusy(true)
    setDone(null)
    const text = file.text
    const steps = wanted.flatMap(({ c, at }) => {
      const change = (value: boolean) => ({ control: c.id, value })
      const on = { t: at, change: change(!c.value) }
      return c.kind === 'button' && at + HOLD < total ? [on, { t: at + HOLD, change: change(!!c.value) }] : [on]
    })
    const times = [...new Set(steps.map((s) => s.t))].sort((a, b) => a - b)
    const moments = times.map((t) => ({ at: seconds(t), changes: steps.filter((s) => s.t === t).map((s) => s.change) }))
    try {
      if (file.state.kind === 'new') file.edit(text) // an untouched starter isn't in the project yet
      await file.flush()
      setDone({ text, out: (await api.callTool(projectId!, 'firmware_run', { ref: file.board.ref, length: seconds(total), moments })) as CodeRun })
    } catch (e) { setDone({ text, error: errorText(e, 'The code couldn’t run.') }) }
    setBusy(false)
  }
  const watch = () => useUi.getState().set({ tab: 'circuit', circuitMode: 'runs', spiceRun: done!.out!.run.id })
  const out = done?.out
  return (
    <section aria-label="Run the code" data-testid="code-run" className="max-h-[45%] shrink-0 overflow-y-auto border-b border-edge bg-panel px-3 py-2 text-sm">
      <form className="flex flex-wrap items-center gap-x-4 gap-y-2" onSubmit={(e) => { e.preventDefault(); if (!wrong && !busy) void run() }}>
        <label className="flex items-center gap-1.5">Run for<input className="field w-16 py-1" inputMode="decimal" value={length} onChange={(e) => setLength(e.target.value)} />seconds</label>
        {buttons.map((c) => (
          <label key={c.id} className="flex items-center gap-1.5">{c.kind === 'button' ? 'Press' : 'Switch'} {c.ref} at
            <input className="field w-16 py-1" inputMode="decimal" placeholder="never" value={presses[c.id] ?? ''} onChange={(e) => setPresses({ ...presses, [c.id]: e.target.value })} />{presses[c.id]?.trim() && 's'}</label>
        ))}
        <button className="btn btn-main" disabled={busy || !!wrong}><Icon name="play" />{busy ? 'Running…' : 'Start'}</button>
        <button type="button" className="btn ml-auto" onClick={onClose}>Close</button>
      </form>
      {wrong && <p role="alert" className="mt-1.5 text-bad">{wrong}</p>}
      {busy && <p role="status" className="mt-1.5 text-soft">The code runs in an imitation of the Arduino’s chip, with your circuit around it. This can take longer than the run itself.</p>}
      {done?.error && <p role="alert" className="mt-1.5 text-bad">{done.error}</p>}
      {out && (
        <div className="mt-2 grid gap-1.5">
          <p role="status" className="flex flex-wrap items-center gap-x-3 gap-y-1"><span className="font-semibold text-good">It ran for {Number(out.seconds.toPrecision(3))} s.</span>
            <button className="btn" onClick={watch}>Watch it in the circuit</button>
            {done!.text !== file.text && <span className="text-soft">You’ve changed the code since.</span>}</p>
          {out.notes.map((n) => <p key={n} className="text-warn">{n}</p>)}
          {out.serial && <div><h2 className="text-soft">What it printed with Serial</h2>
            <pre className="mt-1 max-h-40 overflow-auto rounded border border-edge bg-screen px-2 py-1 font-code whitespace-pre-wrap" data-testid="serial">{out.serial}</pre></div>}
        </div>
      )}
    </section>
  )
}
