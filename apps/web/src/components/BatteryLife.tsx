import { useMemo, useState } from 'react'
import { errorText } from '@/lib/api'
import type { Bench } from '@/lib/bench'
import { fmtQuantity } from '@/lib/units'
import { api, useStudio } from '@/state/studio'
import type { Quantity } from '@/types/forge'
import type { LibraryPart } from './BenchParts'
import { Icon } from './ui'

interface Life {
  summary: string; average_current: Quantity; charge_per_day: Quantity; advice: string[]; warnings: string[]
  boards: { asleep: Quantity }[]; result: { assumptions: string[] }
}
/** Nobody can promise more digits than these. */
const roughly = (q: Quantity) => fmtQuantity({ ...q, value: Number(q.value.toPrecision(2)) })
/** Everything that a new answer depends on. Where parts are drawn doesn't matter. */
const stateOf = (bench: Bench) => JSON.stringify([
  bench.circuit.components.map((c) => [c.ref, c.component_id, c.value, c.params]), bench.circuit.nets.map((n) => [n.name, n.pins]), bench.controls.map((c) => c.value),
])

/** One line for each battery in the circuit, which opens when somebody asks. */
export function BatteryLife({ projectId, bench, library, busy }: { projectId: string; bench: Bench; library: LibraryPart[] | null; busy: boolean }) {
  const batteries = useMemo(() => {
    const known = new Set(library?.filter((p) => p.category === 'power' && p.params.capacity).map((p) => p.id))
    return bench.circuit.components.filter((c) => known.has(c.component_id)).map((c) => c.ref)
  }, [bench.circuit, library])
  const state = useMemo(() => stateOf(bench), [bench])
  if (!batteries.length) return null
  return (
    <section aria-label="Battery life" className="grid gap-3 border-b border-edge p-3 text-sm">
      {batteries.map((ref) => <OneBattery key={ref} projectId={projectId} battery={ref} state={state} busy={busy} />)}
    </section>
  )
}

function OneBattery({ projectId, battery, state, busy }: { projectId: string; battery: string; state: string; busy: boolean }) {
  const runs = useStudio((s) => s.view.runs)
  const order = useStudio((s) => s.view.runOrder)
  const recordings = order.map((id) => runs[id]!.run).filter((r) => r.kind === 'spice_tran' && r.status === 'completed').reverse()
  const [life, setLife] = useState<Life | null>(null)
  const [asked, setAsked] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [waiting, setWaiting] = useState(false)
  const [from, setFrom] = useState('')
  const [sleeps, setSleeps] = useState(false)
  const [awake, setAwake] = useState('2')
  const [asleep, setAsleep] = useState('58')
  const [amount, setAmount] = useState('')
  const now = JSON.stringify([from, sleeps && [awake, asleep, amount], from ? '' : state])
  const complete = !sleeps || (Number(awake) > 0 && Number(asleep) > 0 && amount.trim() !== '' && Number(amount) >= 0)

  const ask = async () => {
    setWaiting(true)
    setError(null)
    const source = from ? { run_id: from } : { draft: true }
    const seconds = (text: string) => ({ value: Number(text), unit: 's' })
    const phases = sleeps
      ? [{ name: 'awake', ...source, duration: seconds(awake) }, { name: 'asleep', current: { value: Number(amount), unit: 'mA' }, duration: seconds(asleep) }]
      : [{ name: 'always', ...source }]
    try { setLife((await api.callTool(projectId, 'calc_battery_life', { ref: battery, phases })) as Life) }
    catch (e) { setLife(null); setError(errorText(e, 'The battery life wasn’t calculated.')) }
    setAsked(now)
    setWaiting(false)
  }
  const addSleep = () => {
    const boards = life?.boards ?? []
    if (!amount && boards.length) setAmount(String(Number(boards.reduce((sum, b) => sum + b.asleep.value, 0).toPrecision(3))))
    setSleeps(true)
  }
  const again = <button className="btn justify-self-start" disabled={waiting || busy || !complete} onClick={() => void ask()}>{waiting ? 'Calculating…' : 'Calculate'}</button>
  const open = life !== null || error !== null
  const old = asked !== now
  return (
    <div className="grid gap-2" data-testid={`life-${battery}`}>
      {!open && <button className="btn justify-self-start" disabled={waiting || busy} onClick={() => void ask()}><Icon name="battery" />{waiting ? 'Calculating…' : `How long will ${battery} last?`}</button>}
      {open && <h3 className="flex font-semibold">Battery {battery}<button className="ml-auto px-1 font-normal text-dim hover:text-ink" aria-label={`Close the life of ${battery}`} title="Close" onClick={() => { setLife(null); setError(null) }}>×</button></h3>}
      {error && <p role="alert" className="text-bad">{error}</p>}
      {life && (
        <div className={`grid gap-1.5 ${old ? 'opacity-50' : ''}`} aria-live="polite">
          <p><b className="text-lg font-semibold">{life.summary}</b><br /><span className="text-soft">at {roughly(life.average_current)} on average, {roughly(life.charge_per_day)} a day</span></p>
          {life.warnings.map((w) => <p key={w} className="flex gap-1.5 text-warn"><Icon name="warn" className="mt-0.5 shrink-0" /><span>{w}</span></p>)}
          <ul className="grid gap-1">{life.advice.map((a) => <li key={a}>{a}</li>)}</ul>
          <details className="text-soft"><summary>What this assumes</summary>
            <ul className="mt-1 grid gap-1.5">{life.result.assumptions.map((a) => <li key={a}>{a}</li>)}</ul>
          </details>
        </div>
      )}
      {open && recordings.length > 0 && (
        <label className="grid gap-1 text-soft">Current from
          <select className="field text-ink" value={from} onChange={(e) => setFrom(e.target.value)}>
            <option value="">the circuit as it is now</option>
            {recordings.map((r) => <option key={r.id} value={r.id}>recording: {r.title || r.id}</option>)}
          </select>
        </label>
      )}
      {open && (sleeps ? (
        <fieldset className="grid gap-1.5">
          <legend className="sr-only">Awake and asleep in turns</legend>
          <Row label="Awake for" unit="s" value={awake} set={setAwake} />
          <Row label="Asleep for" unit="s" value={asleep} set={setAsleep} />
          <Row label="Current while asleep" unit="mA" value={amount} set={setAmount} />
          <button className="justify-self-start text-xs text-soft underline underline-offset-3 hover:text-ink" onClick={() => setSleeps(false)}>It never sleeps</button>
        </fieldset>
      ) : <button className="btn justify-self-start" onClick={addSleep}>Add a sleeping phase</button>)}
      {open && (old || error) && again}
    </div>
  )
}

function Row({ label, unit, value, set }: { label: string; unit: string; value: string; set: (text: string) => void }) {
  return (
    <label className="flex items-center gap-2"><span className="flex-1">{label}</span>
      <input type="number" min="0" step="any" className="field w-20 text-right" value={value} onChange={(e) => set(e.target.value)} /><span className="w-6 text-soft">{unit}</span>
    </label>
  )
}
