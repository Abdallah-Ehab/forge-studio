import { useCallback, useEffect, useMemo, useState, useSyncExternalStore } from 'react'
import { CircuitModes } from '@/components/CircuitModes'
import { CircuitGraphs } from '@/components/CircuitGraphs'
import { Displays } from '@/components/Displays'
import { SchematicSurface, type SimLayer } from '@/components/SchematicSurface'
import { addTrace, type Trace } from '@/components/Scope'
import { Transport } from '@/components/Transport'
import { Empty } from '@/components/ui'
import { voltGradient } from '@/lib/colors'
import { FlowModel } from '@/lib/flow'
import { frameStore, type RunFrames } from '@/lib/frames'
import { layoutCircuit, pieceTerms, type Route } from '@/lib/graph'
import { si } from '@/lib/units'
import { spicePlayback } from '@/state/playback'
import type { RunView } from '@/state/reducer'
import { useStudio } from '@/state/studio'
import { isSpice, useUi, type Selection } from '@/state/ui'
import type { Circuit } from '@/types/forge'

export function RunPicker({ runs, value, onChange, label }: { runs: RunView[]; value: string; onChange: (id: string) => void; label: string }) {
  return (
    <label className="flex items-center gap-2 text-sm text-soft">{label}
      <select aria-label={label} className="field w-auto max-w-72 py-1 text-ink" value={value} onChange={(e) => onChange(e.target.value)}>
        {runs.map(({ run }) => (
          <option key={run.id} value={run.id}>{run.title || run.id}{run.status === 'running' ? ' (running)' : run.verdict === 'fail' || run.status === 'failed' ? ' (failed)' : run.parameters.draft ? ' (your draft)' : ''}</option>
        ))}
      </select>
    </label>
  )
}

/**
 * The channel that says most about a part: its pin with the largest current. `I(ref)` alone is the current into the first
 * pin, which for a servo is the signal wire.
 */
export function mainCurrent(ref: string, run: RunFrames): string | undefined {
  const own = run.channels.filter((c) => c === `I(${ref})` || c.startsWith(`I(${ref}.`))
  const peak = (c: string) => run.column(c).reduce((m, v) => Math.max(m, Math.abs(v)), 0)
  // The plain name wins a tie, for example on a part with two pins.
  return own.map((c) => ({ c, peak: peak(c) })).reduce<{ c: string; peak: number } | undefined>((best, x) => (!best || x.peak > best.peak * 1.001 ? x : best), undefined)?.c
}

export function defaults(circuit: Circuit, run: RunFrames): { volts: Trace[]; amps: Trace[] } {
  const has = (c: string) => run.index.has(c)
  const power = circuit.nets.filter((n) => n.kind === 'power').map((n) => `V(${n.name})`).filter(has)
  const volts = (power.length ? power : run.channels.filter((c) => c.startsWith('V('))).slice(0, 2)
  const motors = circuit.components.filter((c) => c.category === 'motor').flatMap((c) => mainCurrent(c.ref, run) ?? [])
  const amps = (motors.length ? motors : run.channels.filter((c) => c.startsWith('I('))).slice(0, 2)
  const build = (list: string[]) => list.reduce<Trace[]>(addTrace, [])
  return { volts: build(volts), amps: build(amps) }
}

const SCALES = [0.001, 0.01, 0.1, 1, 10]

export function CircuitSimView() {
  const runs = useStudio((s) => s.view.runs)
  const order = useStudio((s) => s.view.runOrder)
  const wanted = useUi((s) => s.spiceRun)
  const list = useMemo(() => order.map((id) => runs[id]!).filter((r) => isSpice(r.run)), [order, runs])
  const active = list.find((r) => r.run.id === wanted) ?? list.at(-1)
  const version = useSyncExternalStore(frameStore.subscribe, frameStore.getVersion)
  const frames = frameStore.get(active?.run.id)
  if (!active) {
    return (
      <div className="flex h-full flex-col">
        <div className="border-b border-edge bg-panel px-3 py-1.5"><CircuitModes /></div>
        <div className="min-h-0 flex-1"><Empty title="No recordings yet">Recordings are simulations that were kept. To make one yourself, open “Build and try”, run the circuit and press “Save as recording”. Simulations by the agent also appear here.</Empty></div>
      </div>
    )
  }
  return (
    <div className="flex h-full flex-col">
      <div className="flex flex-wrap items-center gap-x-5 gap-y-1 border-b border-edge bg-panel px-3 py-1.5">
        <CircuitModes />
        <RunPicker label="Run" runs={list} value={active.run.id} onChange={(id) => useUi.getState().set({ spiceRun: id })} />
        {frames && active.run.kind === 'spice_ac' && <span className="text-sm text-soft">Frequency sweeps aren’t animated.</span>}
        {active.run.status === 'running' && <span className="text-sm text-soft">{active.message} {Math.round(active.progress * 100)}%</span>}
        {frames && <Legend circuit={active.circuit} frames={frames} version={version} />}
      </div>
      {frames ? <Player key={active.run.id} active={active} frames={frames} version={version} />
        : <Empty title={active.run.status === 'running' ? 'Waiting for the first samples' : 'This run has no recording'}>
          {active.run.status === 'running' ? 'The animation starts as soon as they arrive.' : active.run.error ?? 'Its checks are still listed in the inspector.'}
        </Empty>}
    </div>
  )
}

/** Full-scale current: the user's choice, or the largest current in the run rounded up. */
let chosenScale: number | null = null
const scaleListeners = new Set<() => void>()
const useScale = () => useSyncExternalStore((l) => { scaleListeners.add(l); return () => scaleListeners.delete(l) }, () => chosenScale)

function useRanges(circuit: Circuit, frames: RunFrames, version: number) {
  return useMemo(() => {
    const [lo, hi] = frames.range('V(')
    const [ilo, ihi] = frames.range('I(')
    const model = new FlowModel(layoutCircuit({ ...circuit, nets: circuit.nets }), frames)
    return { volts: [lo, hi] as [number, number], peak: Math.max(-ilo, ihi, 1e-9), power: model.peakPower() }
    // A handful of batches per run, so recomputing on each is fine.
  }, [circuit, frames, version]) // eslint-disable-line
}

function Legend({ circuit, frames, version }: { circuit: Circuit; frames: RunFrames; version: number }) {
  const r = useRanges(circuit, frames, version)
  const scale = useScale()
  return (
    <div className="ml-auto flex flex-wrap items-center gap-x-5 gap-y-1 text-sm whitespace-nowrap text-soft">
      <span className="flex items-center gap-2">Voltage <span className="font-read text-xs">{si(r.volts[0], 'V')}</span>
        <span className="h-1.5 w-20 rounded-full" style={{ background: voltGradient }} /><span className="font-read text-xs">{si(r.volts[1], 'V')}</span></span>
      <span className="flex items-center gap-2"><span className="size-4 rounded-full" style={{ background: 'radial-gradient(#ff8c3ccc, transparent 70%)' }} />Power, up to <span className="font-read text-xs">{si(r.power, 'W')}</span></span>
      <label className="flex items-center gap-2" title="Dots move in proportion to current. Lower this to see small currents move."><span className="size-2 rounded-full bg-amp" />Full speed at
        <select className="field w-auto py-1" value={scale ?? 'auto'} onChange={(e) => { chosenScale = e.target.value === 'auto' ? null : Number(e.target.value); scaleListeners.forEach((l) => l()) }}>
          <option value="auto">{si(r.peak, 'A')} (peak)</option>
          {SCALES.map((v) => <option key={v} value={v}>{si(v, 'A')}</option>)}
        </select>
      </label>
    </div>
  )
}

function Player({ active, frames, version }: { active: RunView; frames: RunFrames; version: number }) {
  const { run, circuit } = active
  const selection = useUi((s) => s.selection)
  const picked = useUi((s) => s.scope)
  const [initial] = useState(() => defaults(circuit, frames))
  const scope = picked ?? initial
  const ranges = useRanges(circuit, frames, version)
  const scale = useScale()
  useEffect(() => { spicePlayback.setRun(frames) }, [frames])

  const sim = useMemo((): SimLayer => ({
    run: frames, version, playback: spicePlayback, checks: run.checks,
    options: { range: ranges.volts, fullScale: scale ?? ranges.peak, power: ranges.power },
  }), [frames, version, run.checks, ranges, scale])

  const onSelect = useCallback((s: Selection | null, wire?: { route: Route; index: number }) => {
    const ui = useUi.getState()
    ui.select(s)
    if (!s) return
    const has = (c: string) => frames.index.has(c)
    let { volts, amps } = ui.scope ?? initial
    if (s.kind === 'net' && has(`V(${s.id})`)) volts = addTrace(volts, `V(${s.id})`)
    const main = s.kind === 'component' && mainCurrent(s.id, frames)
    if (main) amps = addTrace(amps, main)
    if (wire) {
      const byRef = layoutCircuit(circuit).byRef
      const terms = pieceTerms(wire.route, wire.route.pieces[wire.index]!, byRef, has)
      if (terms?.length === 1) amps = addTrace(amps, terms[0]!.channel)
    }
    ui.set({ scope: { volts, amps } })
  }, [frames, circuit, initial])

  return (
    <>
      <div className="flex min-h-24 flex-1"><div className="min-w-0 flex-1"><SchematicSurface circuit={circuit} selection={selection} onSelect={onSelect} sim={sim} /></div>
        {run.parameters.displays && <Displays runId={run.id} playback={spicePlayback} className="w-72 max-w-[40%] shrink-0 content-start overflow-y-auto border-l border-edge bg-panel p-3 text-sm" />}</div>
      <Transport playback={spicePlayback} markers={run.markers} />
      <CircuitGraphs id="graphs" run={frames} version={version} scope={scope} onScope={(next) => useUi.getState().set({ scope: next })} playback={spicePlayback} />
    </>
  )
}
