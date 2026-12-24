import { useCallback, useEffect, useRef, useState } from 'react'
import { ApiError, errorText } from '@/lib/api'
import { fieldText, limitText, plainNames, readField, type Dimension, type Dimensions } from '@/lib/dimensions'
import { GATE, humanize } from '@/lib/labels'
import { isQuantity, prettyUnit } from '@/lib/units'
import { readInterference } from '@/state/reducer'
import { api, useStudio } from '@/state/studio'
import { remember } from '@/state/undo'
import type { Params, Part, Scalar } from '@/types/forge'
import { Reopen } from './Header'
import { ParamTable } from './Inspector'

/** A part's named dimensions, to change if that's possible, and otherwise with the reason why not. */
export function PartDimensions({ part }: { part: Part }) {
  const projectId = useStudio((s) => s.projectId)
  const replaying = useStudio((s) => s.replay !== null)
  const version = useStudio((s) => s.live.partVersion[part.id] ?? 0)
  const used = useStudio((s) => s.live.assembly?.instances.filter((i) => i.part_id === part.id).length)
  const stage = useStudio((s) => s.live.project?.stage)
  const [info, setInfo] = useState<Dimensions | null>(null)
  const [reopening, setReopening] = useState(false)
  const newest = useRef(0)
  const load = useCallback(async () => {
    if (!projectId) return
    const mine = ++newest.current
    // Without an answer, such as in the demo, the plain table stays.
    const next = await api.callTool(projectId, 'cad_get_dimensions', { part_id: part.id }).catch(() => null)
    if (mine === newest.current) setInfo(next as Dimensions | null)
  }, [projectId, part.id])
  useEffect(() => { void load(); return () => { newest.current++ } }, [load, version, used, stage])

  if (replaying || !info || !projectId) return <ParamTable params={part.parameters} />
  const values: Params = Object.fromEntries(info.dimensions.map((d) => [d.name, d.value]))
  if (info.fixed || info.locked) return (
    <>
      <ParamTable params={values} />
      <p data-testid="dimensions-why" className="mt-2 rounded border border-edge2 px-2.5 py-1.5 text-sm">{info.fixed ?? info.locked!.reason}
        {!info.fixed && info.locked!.reopen && <button className="btn mt-2 block" onClick={() => setReopening(true)}>Reopen {GATE[info.locked!.reopen].toLowerCase()}…</button>}</p>
      {reopening && info.locked?.reopen && <Reopen gate={info.locked.reopen} onClose={() => setReopening(false)} />}
    </>
  )
  const send = async (changes: Params): Promise<string | null> => {
    try {
      newest.current++ // an answer that is still on its way would be older
      setInfo((await api.callTool(projectId, 'cad_set_dimensions', { part_id: part.id, values: changes })) as Dimensions)
      remember(`Change ${part.name}`, [['cad_set_dimensions', { part_id: part.id, values: Object.fromEntries(Object.keys(changes).map((k) => [k, values[k]!])) }]], [['cad_set_dimensions', { part_id: part.id, values: changes }]])
      return null
    } catch (e) {
      if (e instanceof ApiError && e.code === 'GateLocked') void load() // the reason takes the form's place
      return plainNames(errorText(e, 'The part wasn’t changed.'), info.dimensions)
    }
  }
  return <Form info={info} send={send} />
}

function Form({ info, send }: { info: Dimensions; send: (changes: Params) => Promise<string | null> }) {
  /** Only what the user has typed, so that changes by the agent show up in the other fields. */
  const [typed, setTyped] = useState<Record<string, string>>({})
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [done, setDone] = useState(false)
  const alive = useRef(true)
  useEffect(() => { alive.current = true; return () => { alive.current = false } }, [])
  const changed = info.dimensions.filter((d) => typed[d.name] !== undefined && typed[d.name] !== fieldText(d.value))
  const type = (name: string, text: string) => { setTyped((t) => ({ ...t, [name]: text })); setError(null); setDone(false) }
  const submit = async () => {
    if (busy || !changed.length) return
    const changes: Params = {}
    for (const d of changed) {
      const value: Scalar | null = readField(d, typed[d.name]!)
      if (value === null) { setError(`${humanize(d.name)} must be a number, such as ${fieldText(d.value)}.`); return }
      changes[d.name] = value
    }
    setBusy(true)
    setError(null)
    const problem = await send(changes)
    if (!alive.current) return
    setBusy(false)
    setError(problem)
    setDone(!problem)
    if (!problem) setTyped({})
  }
  return (
    <form aria-label={`Dimensions of ${info.name}`} className="grid gap-1 text-sm" onSubmit={(e) => { e.preventDefault(); void submit() }}>
      {info.dimensions.map((d) => <Field key={d.name} d={d} text={typed[d.name] ?? fieldText(d.value)} changed={changed.includes(d)} busy={busy} onText={(t) => type(d.name, t)} />)}
      {error && <p role="alert" className="mt-1 rounded border border-bad/70 px-2.5 py-1.5">{error}</p>}
      {done && <Changed />}
      {changed.length > 0 && (
        <div className="mt-1.5 grid gap-1.5">
          <p className="text-soft">{info.used > 1 && `This part is used ${info.used} times, and all of them change. `}Other parts don’t move along.</p>
          <div className="flex gap-2">
            <button className="btn btn-main" disabled={busy}>{busy ? 'Making the part…' : 'Change the part'}</button>
            <button type="button" className="btn" disabled={busy} onClick={() => { setTyped({}); setError(null) }}>Cancel</button>
          </div>
        </div>
      )}
      {info.notes.map((n) => <p key={n} className="mt-1 text-soft">{n}</p>)}
    </form>
  )
}

/** After a change: what it means, and the check that shows whether everything still fits. */
function Changed() {
  const projectId = useStudio((s) => s.projectId)
  const [state, setState] = useState<'idle' | 'busy' | { text: string; bad: boolean }>('idle')
  const check = async () => {
    setState('busy')
    try {
      const found = readInterference(await api.callTool(projectId!, 'assembly_check_interference', {}))
      setState(!found ? { text: 'The result couldn’t be read.', bad: true } : found.length
        ? { text: found.length === 1 ? '1 pair of parts overlaps. It’s listed in the 3D view.' : `${found.length} pairs of parts overlap. They’re listed in the 3D view.`, bad: true }
        : { text: 'No parts overlap.', bad: false })
    } catch (e) { setState({ text: errorText(e, 'The check didn’t run.'), bad: true }) }
  }
  return (
    <div className="mt-1 grid gap-1.5">
      <p role="status" className="text-good">Changed. Earlier checks and simulations no longer count for the new shape.</p>
      {typeof state === 'object' ? <p className={state.bad ? 'text-bad' : 'text-good'}>{state.text}</p>
        : <button type="button" className="btn justify-self-start" disabled={state === 'busy'} onClick={() => void check()}>{state === 'busy' ? 'Checking…' : 'Check if parts overlap'}</button>}
    </div>
  )
}

function Field({ d, text, changed, busy, onText }: { d: Dimension; text: string; changed: boolean; busy: boolean; onText: (text: string) => void }) {
  const label = humanize(d.name)
  const limit = limitText(d)
  const unit = isQuantity(d.value) ? prettyUnit(d.value.unit) : ''
  const look = `field w-24 py-0.5 ${changed ? 'border-beam' : ''}`
  return (
    <label className="flex items-center gap-2">
      <span className="min-w-0 flex-1 text-soft [overflow-wrap:anywhere]">{label}</span>
      {d.choices ? <select className={look} disabled={busy} value={text} onChange={(e) => onText(e.target.value)}>{d.choices.map((c) => <option key={c}>{c}</option>)}</select>
        : d.kind === 'boolean' ? <input type="checkbox" className="accent-beam" disabled={busy} checked={text === 'true'} onChange={(e) => onText(String(e.target.checked))} />
        : <input className={`${look} text-right font-read text-xs`} inputMode={d.kind === 'text' ? 'text' : 'decimal'} disabled={busy} value={text} title={limit ? `Must be ${limit}` : undefined} onChange={(e) => onText(e.target.value)} />}
      <span className="w-7 text-soft">{unit}</span>
    </label>
  )
}
