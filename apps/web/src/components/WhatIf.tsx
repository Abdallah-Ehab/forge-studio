import { useMemo, useState } from 'react'
import { errorText } from '@/lib/api'
import { TRACES } from '@/lib/colors'
import { si } from '@/lib/units'
import { choices, essence, range, switchedOff, valueText, type Spread, type Sweep } from '@/lib/whatif'
import { api } from '@/state/studio'
import type { Control } from '@/lib/bench'
import type { Circuit } from '@/types/forge'
import { Icon } from './ui'

const [W, H] = [220, 70]

/** Tries the draft with other values, and with parts that are a bit off. The draft itself stays as it is. */
export function WhatIf({ projectId, circuit, controls, valueOf, watch, live, use }: {
  projectId: string; circuit: Circuit; controls: Control[]; valueOf: (ref: string) => unknown; watch: string[]; live: boolean
  use: (id: string, value: number, unit: string) => void
}) {
  const list = useMemo(() => choices(circuit, controls, valueOf), [circuit, controls, valueOf])
  const off = switchedOff(controls)
  if (!list.length) return <p className="p-3 text-sm text-soft">There is nothing to vary yet. Add a resistor, a capacitor or a supply.</p>
  return (
    <div className="grid gap-5 p-3 text-sm">
      {off.length > 0 && <p className="text-warn" data-testid="as-it-is">It is tried as the circuit is now: {off.slice(0, 4).join(', ')}{off.length > 4 && ` and ${off.length - 4} more`}. To test it switched on, operate the controls first.</p>}
      {live && <p className="text-soft">Stop live mode to try something here.</p>}
      <OtherValues {...{ projectId, circuit, controls, list, watch, live, use }} />
      <RealParts {...{ projectId, circuit, controls, watch, live }} />
    </div>
  )
}

function useCall<T>(projectId: string, tool: string) {
  const [out, setOut] = useState<{ value: T; of: string } | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const call = async (args: object, of: string) => {
    setBusy(true)
    setError(null)
    try { setOut({ value: (await api.callTool(projectId, tool, args)) as T, of }) } catch (e) { setOut(null); setError(errorText(e, 'That couldn’t be tried.')) }
    setBusy(false)
  }
  return { out, busy, error, setError, call }
}

const Old = () => <p className="text-warn">The circuit has changed since then. Try it again.</p>

function OtherValues({ projectId, circuit, controls, list, watch, live, use }: {
  projectId: string; circuit: Circuit; controls: Control[]; list: ReturnType<typeof choices>; watch: string[]; live: boolean; use: (id: string, value: number, unit: string) => void
}) {
  const [id, setId] = useState(list[0]!.id)
  const choice = list.find((c) => c.id === id) ?? list[0]!
  const [ends, setEnds] = useState<{ of: string; low: string; high: string } | null>(null) // null: the suggested ones
  const { low, high } = ends?.of === choice.id ? ends : choice
  const { out, busy, error, setError, call } = useCall<Sweep>(projectId, 'bench_try_values')
  const [at, setAt] = useState(0)
  const start = async () => {
    const found = range(choice, low, high)
    if (typeof found === 'string') { setError(found); return }
    setEnds({ of: choice.id, low, high }) // or the suggestion moves when a value is used
    await call({ vary: choice.id, ...found, watch }, essence(circuit, controls, choice.id))
    setAt(4)
  }
  const sweep = out?.value
  const one = sweep?.tried[Math.min(at, sweep.tried.length - 1)]
  return (
    <section aria-label="Try other values" className="grid gap-2">
      <h3 className="font-semibold">What if a value were different?</h3>
      <label className="grid gap-1">Change
        <select className="field" value={choice.id} onChange={(e) => { setId(e.target.value); setError(null) }}>{list.map((c) => <option key={c.id} value={c.id}>{c.label}</option>)}</select>
      </label>
      <form className="flex items-end gap-1.5" onSubmit={(e) => { e.preventDefault(); void start() }}>
        {([['from', low], ['to', high]] as const).map(([name, text]) => (
          <label key={name} className="grid min-w-0 flex-1 gap-1">{name}
            <input className="field" aria-label={`Try ${name}`} value={text} onChange={(e) => setEnds({ of: choice.id, low, high, [name === 'from' ? 'low' : 'high']: e.target.value })} />
          </label>
        ))}
        <button className="btn btn-main" disabled={busy || live}>{busy ? 'Trying…' : 'Try'}</button>
      </form>
      {error && <p role="alert" className="text-bad">{error}</p>}
      {sweep && one && (
        <div className="grid gap-2" data-testid="sweep">
          {out.of !== essence(circuit, controls, sweep.vary) && <Old />}
          {(sweep.tried.find((t) => t.seen.length)?.seen ?? []).map((s, i) => <Curve key={s.channel} sweep={sweep} channel={s.channel} color={TRACES[i % TRACES.length]!} at={at} pick={setAt} />)}
          <input type="range" aria-label="Look at one value" className="w-full accent-beam" min={0} max={sweep.tried.length - 1} value={at} onChange={(e) => setAt(Number(e.target.value))} aria-valuetext={valueText(one.value, sweep.unit)} />
          <div className="flex items-center gap-2"><b className="font-read font-normal">{valueText(one.value, sweep.unit)}</b>
            <button className="btn ml-auto" disabled={live} onClick={() => use(sweep.vary, one.value, sweep.unit)}>Use this value</button></div>
          {one.error ? <p className="text-bad">{one.error}</p> : one.problems.length
            ? <ul className="grid gap-1 text-bad">{one.problems.map((p) => <li key={p}>{p}</li>)}</ul>
            : <p className="flex items-center gap-1.5 text-good"><Icon name="check" />No limits exceeded</p>}
          <p className="text-soft">{sweep.fine.length === sweep.tried.length ? 'All of these values are fine.' : sweep.fine.length ? 'Values with a red dot break a limit.' : 'Each of these values breaks a limit.'}</p>
        </div>
      )}
    </section>
  )
}

/** One signal against the value that was varied. The band shows how far it moves during a run. */
function Curve({ sweep, channel, color, at, pick }: { sweep: Sweep; channel: string; color: string; at: number; pick: (n: number) => void }) {
  const points = sweep.tried.flatMap((t, n) => { const s = t.seen.find((x) => x.channel === channel); return s ? [{ n, s, bad: t.problems.length > 0 }] : [] })
  const top = Math.max(...points.map((p) => p.s.highest), 0)
  const bottom = Math.min(...points.map((p) => p.s.lowest), 0)
  const last = sweep.tried.length - 1
  const x = (n: number) => 6 + (n / last) * (W - 12) // the values are evenly spaced, by ratio or by difference
  const y = (v: number) => H - 6 - ((v - bottom) / (top - bottom || 1)) * (H - 12)
  const line = (key: 'average' | 'lowest' | 'highest', list = points) => list.map((p) => `${x(p.n).toFixed(1)},${y(p.s[key]).toFixed(1)}`).join(' ')
  const here = points.find((p) => p.n === at)?.s
  const unit = points[0]!.s.unit
  return (
    <figure className="text-xs">
      <figcaption className="flex items-center gap-1.5"><span className="h-0.5 w-3" style={{ background: color }} />{channel}<b className="ml-auto font-read font-normal">{here ? si(here.average, unit) : 'no result'}</b></figcaption>
      <svg viewBox={`0 0 ${W} ${H}`} className="screen mt-1 w-full rounded border border-edge" role="img" aria-label={`${channel} from ${si(points[0]!.s.average, unit)} to ${si(points.at(-1)!.s.average, unit)}`}>
        <line x1={x(at)} x2={x(at)} y1={0} y2={H} stroke="currentColor" opacity={0.3} />
        <polygon points={`${line('highest')} ${line('lowest', [...points].reverse())}`} fill={color} opacity={0.18} />
        <polyline points={line('average')} fill="none" stroke={color} strokeWidth={1.5} />
        {points.map((p) => <circle key={p.n} cx={x(p.n)} cy={y(p.s.average)} r={p.n === at ? 4 : 2.8} className={`cursor-pointer ${p.bad ? 'fill-bad' : ''}`} fill={p.bad ? undefined : color} onClick={() => pick(p.n)}><title>{`${valueText(sweep.tried[p.n]!.value, sweep.unit)}: ${si(p.s.average, unit)}`}</title></circle>)}
      </svg>
      <div className="flex justify-between font-read text-soft"><span>{valueText(sweep.tried[0]!.value, sweep.unit)}</span><span>{valueText(sweep.tried[last]!.value, sweep.unit)}</span></div>
    </figure>
  )
}

const GROUPS = [['resistors', 'Resistors', [0, 1, 2, 5, 10, 20]], ['capacitors', 'Capacitors', [0, 5, 10, 20, 50]], ['supplies', 'Supplies', [0, 1, 2, 5, 10, 20]]] as const

function RealParts({ projectId, circuit, controls, watch, live }: { projectId: string; circuit: Circuit; controls: Control[]; watch: string[]; live: boolean }) {
  const [off, setOff] = useState({ resistors: 5, capacitors: 20, supplies: 5 })
  const { out, busy, error, call } = useCall<Spread>(projectId, 'bench_try_spread')
  const spread = out?.value
  return (
    <section aria-label="Try with real parts" className="grid gap-2 border-t border-edge pt-4">
      <h3 className="font-semibold">Does it work with real parts?</h3>
      <p className="text-soft">Real parts are never exact. The last ring of a resistor says how far off it may be: gold is 5 %.</p>
      <div className="flex gap-1.5">
        {GROUPS.map(([key, name, steps]) => (
          <label key={key} className="grid min-w-0 flex-1 gap-1 text-xs">{name}
            <select className="field px-1" value={off[key]} onChange={(e) => setOff({ ...off, [key]: Number(e.target.value) })}>{steps.map((s) => <option key={s} value={s}>{s ? `±${s} %` : 'exact'}</option>)}</select>
          </label>
        ))}
      </div>
      <button className="btn justify-self-start" disabled={busy || live} onClick={() => void call({ ...off, watch }, essence(circuit, controls))}>{busy ? 'Trying the worst cases…' : 'Try the worst cases'}</button>
      {error && <p role="alert" className="text-bad">{error}</p>}
      {spread && (
        <div className="grid gap-3" data-testid="spread">
          {out.of !== essence(circuit, controls) && <Old />}
          {spread.sometimes.length ? (
            <div className="text-bad"><h4 className="flex items-center gap-1.5 font-semibold"><Icon name="warn" />It can go wrong</h4><ul className="mt-1 grid gap-1">{spread.sometimes.map((p) => <li key={p}>{p}</li>)}</ul></div>
          ) : spread.always.length ? <p className="text-warn">The circuit has problems with exact values already. Solve those first.</p>
            : <p className="flex items-center gap-1.5 text-good"><Icon name="check" />No limit exceeded in {spread.runs} runs</p>}
          {spread.signals.map((s, i) => <Reach key={s.channel} s={s} color={TRACES[i % TRACES.length]!} />)}
          <details className="text-soft"><summary>What was tried</summary><ul className="mt-1 grid gap-1">{[...spread.varied, ...spread.assumptions].map((v) => <li key={v}>{v}</li>)}</ul></details>
        </div>
      )}
    </section>
  )
}

function Reach({ s, color }: { s: Spread['signals'][number]; color: string }) {
  const change = (v: number) => (Math.abs(s.normal) > 1e-9 ? ` (${v < s.normal ? '−' : '+'}${Math.round(Math.abs(v / s.normal - 1) * 100)} %)` : '')
  const place = (v: number) => `${((v - s.lowest) / (s.highest - s.lowest || 1)) * 100}%`
  return (
    <figure className="text-xs">
      <figcaption className="flex justify-between"><span>{s.channel}</span><b className="font-read font-normal">{si(s.normal, s.unit)}</b></figcaption>
      <div className="relative my-1.5 h-1.5 rounded" style={{ background: color }}><span className="absolute -top-1 h-3.5 w-0.5 bg-ink" style={{ left: place(s.normal) }} /></div>
      <div className="flex justify-between font-read text-soft"><span>{si(s.lowest, s.unit)}{change(s.lowest)}</span><span>{si(s.highest, s.unit)}{change(s.highest)}</span></div>
      {s.most && <p className="mt-0.5 text-soft">{s.most} matters most, with {Math.round(s.share * 100)} % of the movement.</p>}
    </figure>
  )
}
