import { useEffect, useRef, type ReactNode } from 'react'
import { frameStore } from '@/lib/frames'
import { pinTerm } from '@/lib/graph'
import { humanize, materialName } from '@/lib/labels'
import { si } from '@/lib/units'
import { spicePlayback } from '@/state/playback'
import type { RunView } from '@/state/reducer'
import { useStudio } from '@/state/studio'
import { isSpice, useUi } from '@/state/ui'
import type { Params, Part, Requirement, SimCheck, SimRun } from '@/types/forge'
import { PlacePart } from './ByHand'
import { PartDimensions } from './PartDimensions'
import { addTrace } from './Scope'
import { Icon, Reading, VerdictMark, verdictText } from './ui'

export function Inspector() {
  return (
    <aside aria-label="Inspector" className="flex min-h-0 flex-col gap-5 overflow-y-auto px-4 py-4">
      <Selected />
      <Checklist />
    </aside>
  )
}

const H = ({ children }: { children: ReactNode }) => <h2 className="mb-1.5 text-base font-semibold">{children}</h2>

export function ParamTable({ params }: { params: Params }) {
  const rows = Object.entries(params)
  if (!rows.length) return null
  return (
    <table className="w-full text-sm">
      <tbody>{rows.map(([k, v]) => (
        <tr key={k} className="border-b border-edge last:border-0"><th scope="row" className="py-1 pr-3 text-left font-normal text-soft">{humanize(k)}</th><td className="py-1 text-right"><Reading v={v} /></td></tr>
      ))}</tbody>
    </table>
  )
}

/** The circuit run whose values the inspector shows: the one open in the circuit view. */
function useSpiceRun(): RunView | undefined {
  const open = useUi((s) => s.spiceRun)
  return useStudio((s) => {
    const id = open ?? s.view.runOrder.findLast((r) => isSpice(s.view.runs[r]!.run))
    return id ? s.view.runs[id] : undefined
  })
}

function LiveValue({ compute, unit }: { compute: (t: number) => number; unit: string }) {
  const el = useRef<HTMLSpanElement>(null)
  useEffect(() => spicePlayback.onReadout((t) => { if (el.current) el.current.textContent = si(compute(t), unit) }), [compute, unit])
  return <span ref={el} className="font-read text-xs" />
}

function Selected() {
  const sel = useUi((s) => s.selection)
  const tab = useUi((s) => s.tab)
  const view = useStudio((s) => s.view)
  const replaying = useStudio((s) => s.replay !== null)
  const spice = useSpiceRun()
  const mode = useUi((s) => s.circuitMode)
  const draft = useUi((s) => s.draft)
  const recorded = tab === 'circuit' && mode === 'runs'
  const circuit = recorded && spice ? spice.circuit : (tab === 'circuit' && mode === 'edit' && draft) || view.circuit
  const frames = recorded ? frameStore.get(spice?.run.id) : undefined
  if (!sel) return <p className="text-sm text-soft">Select a component, wire or part to see its details.</p>
  if (sel.kind === 'component') {
    const c = circuit.components.find((x) => x.ref === sel.id)
    if (!c) return null
    const has = (ch: string) => !!frames?.index.has(ch)
    return (
      <section>
        <H>{c.ref}</H>
        <p className="text-sm">{c.value !== null && <><Reading v={c.value} />, </>}<span className="text-soft">{c.component_id}</span></p>
        <div className="mt-2"><ParamTable params={c.params} /></div>
        <table className="mt-3 w-full text-sm">
          <thead className="text-left text-soft"><tr><th className="py-1 font-normal">Pin</th><th className="font-normal">Net</th>{frames && <th className="text-right font-normal">Current in</th>}</tr></thead>
          <tbody>
            {c.pins.map((p) => {
              const net = circuit.nets.find((n) => n.pins.some((q) => q.ref === c.ref && q.pin === p.id))
              const term = pinTerm(c, p.id, has)
              return (
                <tr key={p.id} className="border-t border-edge">
                  <td className="py-1">{p.name || p.id}</td>
                  <td>{net ? <button className="underline underline-offset-3 hover:text-ink" onClick={() => useUi.getState().select({ kind: 'net', id: net.name })}>{net.name}</button> : <span className="text-dim">Not connected</span>}</td>
                  {frames && <td className="text-right">{term
                    ? <button title="Show on the scope" className="hover:underline" onClick={() => {
                        const ui = useUi.getState()
                        if (ui.scope) ui.set({ scope: { ...ui.scope, amps: addTrace(ui.scope.amps, term.channel) } })
                      }}><LiveValue unit="A" compute={(t) => term.sign * frames.value(term.channel, t)} /></button>
                    : <span className="text-dim">No data</span>}</td>}
                </tr>
              )
            })}
          </tbody>
        </table>
      </section>
    )
  }
  if (sel.kind === 'net') {
    const n = circuit.nets.find((x) => x.name === sel.id)
    if (!n) return null
    return (
      <section>
        <H>{n.name}</H>
        {frames?.index.has(`V(${n.name})`) && <p className="text-sm text-soft">Voltage now <LiveValue unit="V" compute={(t) => frames.value(`V(${n.name})`, t)} /></p>}
        <ul className="mt-2 text-sm">
          {n.pins.map((p) => <li key={`${p.ref}.${p.pin}`}><button className="underline underline-offset-3" onClick={() => useUi.getState().select({ kind: 'component', id: p.ref })}>{p.ref}</button> <span className="text-soft">pin {p.pin}</span></li>)}
        </ul>
      </section>
    )
  }
  if (sel.kind === 'instance') {
    const inst = view.assembly?.instances.find((i) => i.id === sel.id)
    const part = view.parts[inst?.part_id ?? sel.id]
    if (!part) return null
    return (
      <section data-testid="part-inspector">
        <H>{part.name}</H>
        <p className="mb-2 text-sm text-soft">{part.material ? materialName(part.material) : 'No material set'}{part.mass && <>, <Reading v={part.mass} /></>}</p>
        <Sizes part={part} parts={view.parts} />
        {inst && !replaying && <PlacePart key={`place ${inst.id}`} instance={inst} />}
        {part.script_path && <p className="mt-2 text-sm break-all text-soft">Built by {part.script_path}</p>}
      </section>
    )
  }
  if (sel.kind === 'run') {
    const r = view.runs[sel.id]
    return r ? <RunDetails run={r.run} /> : null
  }
  return null
}

/** A part's dimensions, or for a combined part those of the shapes that it's made of. */
function Sizes({ part, parts }: { part: Part; parts: Record<string, Part> }) {
  const shapes = part.combined ? [parts[part.combined.first], parts[part.combined.second]] : []
  if (!shapes.length) return <PartDimensions key={part.id} part={part} />
  return <div className="grid gap-3">{shapes.map((p, i) => p && <div key={`${p.id} ${i}`}><h3 className="text-sm font-semibold">{p.name}</h3><Sizes part={p} parts={parts} /></div>)}</div>
}

export function CheckRow({ c }: { c: SimCheck }) {
  return (
    <li className="flex gap-2 py-1.5">
      <Icon name={c.passed ? 'check' : c.severity === 'warning' ? 'warn' : 'cross'} className={`mt-0.5 ${c.passed ? 'text-good' : c.severity === 'warning' ? 'text-warn' : 'text-bad'}`} />
      <div className="min-w-0">
        <p>{c.name}</p>
        {typeof c.actual !== 'boolean' && <p className="text-soft"><Reading v={c.actual} className="text-ink" />{c.actual !== null && ' measured'}, <Reading v={c.expected} /> expected</p>}
        {c.message && <p className="text-soft">{c.message}</p>}
      </div>
    </li>
  )
}

export function Derivation({ run }: { run: SimRun }) {
  return (
    <ol className="space-y-2 text-sm">
      {run.derivation.map((d) => (
        <li key={d.title}>
          <p className="text-soft">{d.title}</p>
          <p className="font-read text-xs">{d.formula}{d.substitution && <span className="text-soft"> = {d.substitution}</span>} = <Reading v={d.result} className="font-bold" /></p>
          {d.source && <p className="text-xs text-dim">{d.source}</p>}
        </li>
      ))}
    </ol>
  )
}

function RunDetails({ run }: { run: SimRun }) {
  return (
    <section data-testid="run-details">
      <H>{run.title || run.id}</H>
      <p className="flex items-center gap-2 text-sm"><VerdictMark run={run} />{run.parameters.draft ? 'A run of your draft. It doesn’t count for approvals.' : verdictText(run)}</p>
      {run.error && <p className="mt-1 text-sm text-bad">{run.error}</p>}
      {run.derivation.length > 0 && <div className="mt-3"><Derivation run={run} /></div>}
      <ul className="mt-1 divide-y divide-edge text-sm">{run.checks.map((c) => <CheckRow key={c.name} c={c} />)}</ul>
      {run.assumptions.length > 0 && (
        <div className="mt-2 text-sm text-soft">
          <h3 className="font-semibold text-ink">Assumptions</h3>
          <ul className="list-disc pl-5">{run.assumptions.map((a) => <li key={a}>{a}</li>)}</ul>
        </div>
      )}
      <p className="mt-2 text-sm text-soft">{run.kind === 'engcalc' ? 'Hand calculation.' : run.kind === 'geometry' ? 'Measured on the 3D model, not on real parts.' : 'Simulation, not a measurement. Real parts can behave differently.'}</p>
    </section>
  )
}

/** Latest result per requirement: a later run replaces an earlier one. */
function Checklist() {
  const reqs = useStudio((s) => s.view.requirements)
  const runs = useStudio((s) => s.view.runs)
  const order = useStudio((s) => s.view.runOrder)
  if (!reqs.length) return null
  const result = (r: Requirement): { ok: boolean; run: SimRun } | null => {
    for (let i = order.length - 1; i >= 0; i--) {
      const { run } = runs[order[i]!]!
      const checks = run.checks.filter((c) => c.requirement_ids.includes(r.id))
      if (checks.length) return { ok: checks.every((c) => c.passed), run }
    }
    return null
  }
  return (
    <section>
      <H>Requirements</H>
      <ul className="text-sm">
        {reqs.map((r) => {
          const res = result(r)
          return (
            <li key={r.id}>
              <button disabled={!res} onClick={() => res && useUi.getState().openRun(res.run)} className="flex w-full gap-2 rounded px-1 py-1 text-left enabled:hover:bg-raised" title={res ? `Checked by ${res.run.title}` : 'Not checked yet'}>
                {res ? <Icon name={res.ok ? 'check' : 'cross'} className={`mt-0.5 ${res.ok ? 'text-good' : 'text-bad'}`} /> : <span className="m-[5px] size-1.5 shrink-0 rounded-full bg-edge2" />}
                <span>{r.text}<span className="sr-only">{res ? (res.ok ? ', met' : ', not met') : ', not checked yet'}</span></span>
              </button>
            </li>
          )
        })}
      </ul>
    </section>
  )
}
