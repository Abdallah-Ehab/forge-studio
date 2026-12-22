import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { SchematicSurface, type SimLayer } from '@/components/SchematicSurface'
import { addTrace, Scope, type Trace } from '@/components/Scope'
import { Empty, Icon, Segmented } from '@/components/ui'
import { errorText } from '@/lib/api'
import { grow, withPending, type Bench, type BenchRun, type Control, type ControlValue, type Pending, type PinSetting, type Scales } from '@/lib/bench'
import { FlowModel } from '@/lib/flow'
import { RunFrames } from '@/lib/frames'
import { layoutCircuit } from '@/lib/graph'
import { prettyUnit, sig, toBase } from '@/lib/units'
import { benchPlayback } from '@/state/playback'
import { api, useStudio } from '@/state/studio'
import { useUi, type Selection } from '@/state/ui'
import { defaults, mainCurrent } from './CircuitSimView'

interface Shown { result: BenchRun; frames: RunFrames | null; scales: Scales | null }
const LENGTHS = [5, 20, 100, 500]
let runs = 0

function toFrames(result: BenchRun): RunFrames | null {
  const first = result.frames[0]
  if (!first) return null
  // Every run needs its own id, because graphs with the same id share their cursor.
  const frames = new RunFrames(`bench-${++runs}`, first.kind, first.channels, first.t0, first.dt)
  for (const batch of result.frames) frames.append(batch)
  return frames
}

/** Talks to the server. While one run is busy, only the newest value of each control waits. */
function useBench(projectId: string) {
  const [bench, setBench] = useState<Bench | null>(null)
  const [shown, setShown] = useState<Shown | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [pending, setPending] = useState<Pending>(new Map())
  const [busy, setBusy] = useState(false)
  const queue = useRef<{ changes: Pending; duration: number | null; wanted: boolean }>({ changes: new Map(), duration: null, wanted: false })
  const running = useRef(false)
  const alive = useRef(true)
  useEffect(() => { alive.current = true; return () => { alive.current = false; benchPlayback.setRun(undefined) } }, [])

  const pump = useCallback(async () => {
    if (running.current) return
    running.current = true
    setBusy(true)
    while (queue.current.wanted && alive.current) {
      const { changes, duration } = queue.current
      queue.current = { changes: new Map(), duration: null, wanted: false }
      try {
        const result = (await api.callTool(projectId, 'bench_simulate', {
          changes: [...changes].map(([control, value]) => ({ control, value })), frames: true,
          ...(duration === null ? {} : { duration: { value: duration, unit: 'ms' } }),
        })) as BenchRun
        if (!alive.current) return
        const frames = toFrames(result)
        setBench(result.bench)
        setShown((old) => {
          const watts = frames ? new FlowModel(layoutCircuit(result.bench.circuit), frames).peakPower() : 0
          return { result, frames, scales: frames ? grow(old?.scales ?? null, result.levels, watts) : (old?.scales ?? null) }
        })
        setError(null)
      } catch (e) {
        if (!alive.current) return
        setError(errorText(e, 'The circuit wasn’t simulated.'))
      }
      setPending(new Map(queue.current.changes))
    }
    running.current = false
    if (alive.current) setBusy(false)
  }, [projectId])

  const operate = useCallback((id: string, value: ControlValue) => {
    queue.current.changes.set(id, value)
    queue.current.wanted = true
    setPending((old) => new Map(old).set(id, value))
    void pump()
  }, [pump])
  const setDuration = useCallback((ms: number) => {
    queue.current.duration = ms
    queue.current.wanted = true
    void pump()
  }, [pump])
  const open = useCallback(async (reset: boolean) => {
    try {
      const next = (await api.callTool(projectId, 'bench_open', { reset })) as Bench
      if (!alive.current) return
      setBench(next)
      setError(null)
      if (reset) { setShown(null); setPending(new Map()) }
      queue.current.wanted = true
      void pump()
    } catch (e) { if (alive.current) setError(errorText(e, 'The live circuit wasn’t opened.')) }
  }, [projectId, pump])
  return { bench: bench && withPending(bench, pending), shown, error, busy, operate, setDuration, open }
}

export function BenchView() {
  const projectId = useStudio((s) => s.projectId)
  const any = useStudio((s) => s.live.circuit.components.length > 0)
  if (!any || !projectId) return <Empty title="No circuit yet">When the project has a circuit, you can operate it here: press its buttons, turn its knobs and see what happens.</Empty>
  return <LiveBench key={projectId} projectId={projectId} />
}

function LiveBench({ projectId }: { projectId: string }) {
  const { bench, shown, error, busy, operate, setDuration, open } = useBench(projectId)
  const design = useStudio((s) => s.live.circuit)
  const selection = useUi((s) => s.selection)
  const [traces, setTraces] = useState<{ volts: Trace[]; amps: Trace[] } | null>(null)
  useEffect(() => { void open(false) }, [open, design])

  const frames = shown?.frames ?? null
  const circuit = bench?.circuit
  const pwm = !!bench?.controls.some((c) => c.kind === 'pin' && (c.value as PinSetting).level === 'pwm')
  useEffect(() => {
    if (!frames) return
    const p = benchPlayback
    // PWM repeats the settled half. Anything else stays at its end, with current still flowing.
    p.tail = pwm ? frames.duration / 2 : frames.duration
    p.setSpeed(4)
    p.setRun(frames)
    const at = shown?.result.changed_at
    p.seek(at ? toBase(at) * 0.6 : p.tail)
  }, [frames]) // eslint-disable-line

  const scope = useMemo(() => traces ?? (circuit && frames ? defaults(circuit, frames) : null), [traces, circuit, frames])
  const sim = useMemo((): SimLayer | undefined => (frames && shown?.scales ? {
    run: frames, version: 0, playback: benchPlayback, checks: shown.result.checks.filter((c) => !c.passed),
    options: { range: shown.scales.volts, fullScale: shown.scales.amps, power: shown.scales.watts, hot: new Set(shown.result.checks.filter((c) => !c.passed).flatMap((c) => c.refs)) },
  } : undefined), [frames, shown])

  const switches = useMemo(() => new Map(bench?.controls.filter((c) => c.kind === 'switch' || c.kind === 'button').map((c) => [c.ref, c])), [bench?.controls])
  const operable = useMemo(() => new Set(switches.keys()), [switches])
  const onSelect = useCallback((s: Selection | null) => {
    useUi.getState().select(s)
    const control = s?.kind === 'component' ? switches.get(s.id) : undefined
    if (control) { operate(control.id, control.value !== true); return }
    if (!s || !frames || !scope) return
    const volt = `V(${s.id})`
    const main = s.kind === 'component' ? mainCurrent(s.id, frames) : undefined
    if (s.kind === 'net' && frames.index.has(volt)) setTraces({ ...scope, volts: addTrace(scope.volts, volt) })
    else if (main) setTraces({ ...scope, amps: addTrace(scope.amps, main) })
  }, [switches, operate, frames, scope])

  if (!bench || !circuit) return error ? <Empty title="The live circuit isn’t available">{error}</Empty> : <p className="p-8 text-soft">Copying the circuit…</p>
  const trouble = error ?? shown?.result.error ?? null
  const problems = error ? [] : (shown?.result.problems ?? [])
  return (
    <div className="grid h-full grid-cols-[minmax(0,1fr)_260px]" data-testid="bench" data-busy={busy}>
      <div className="flex min-h-0 min-w-0 flex-col">
        <div className="flex flex-wrap items-center gap-x-4 gap-y-1 border-b border-edge bg-panel px-3 py-1.5 text-sm text-soft">
          <span>This is a copy. Nothing you do here changes the design.</span>
          {bench.design_changed && <span className="text-warn">The design has changed since.</span>}
          <button className="btn ml-auto" onClick={() => void open(true)}><Icon name="history" />Start over</button>
        </div>
        <div className="min-h-0 flex-1"><SchematicSurface circuit={circuit} selection={selection} onSelect={onSelect} sim={sim} operable={operable} /></div>
        {frames && scope && (
          <div className="grid h-52 shrink-0 grid-rows-2">
            <Scope title="Voltage" unit="V" run={frames} version={0} traces={scope.volts} playback={benchPlayback} onRemove={(ch) => setTraces({ ...scope, volts: scope.volts.filter((t) => t.channel !== ch) })} />
            <Scope title="Current" unit="A" run={frames} version={0} traces={scope.amps} playback={benchPlayback} onRemove={(ch) => setTraces({ ...scope, amps: scope.amps.filter((t) => t.channel !== ch) })} />
          </div>
        )}
      </div>
      <aside aria-label="Controls" className="flex min-h-0 flex-col overflow-y-auto border-l border-edge bg-panel">
        <section aria-label="Problems" className="border-b border-edge p-3 text-sm" aria-live="polite">
          {trouble || problems.length ? (
            <>
              <h3 className="flex items-center gap-1.5 font-semibold text-bad"><Icon name="warn" />{trouble ?? (problems.length === 1 ? '1 problem' : `${problems.length} problems`)}</h3>
              <ul className="mt-1 grid gap-1.5">{problems.map((p) => <li key={p}>{p}</li>)}</ul>
            </>
          ) : shown ? <p className="flex items-center gap-1.5 text-good"><Icon name="check" />No limits exceeded</p> : <p className="text-soft">Simulating…</p>}
        </section>
        <section className="grid gap-4 p-3">
          <h3 className="text-sm font-semibold">Controls</h3>
          {bench.controls.length ? bench.controls.map((c) => <ControlRow key={c.id} c={c} set={(v) => operate(c.id, v)} />)
            : <p className="text-sm text-soft">This circuit has nothing to operate.</p>}
        </section>
        <section className="mt-auto border-t border-edge p-3 text-sm">
          <p className="mb-1.5 text-soft">Length of each run</p>
          <Segmented label="Length of each run" value={Math.round(toBase(bench.duration) * 1000)} onChange={setDuration} options={LENGTHS.map((v) => ({ value: v, label: `${v} ms` }))} />
          {!!shown?.result.assumptions.length && (
            <details className="mt-3 text-soft"><summary>What this leaves out</summary>
              <ul className="mt-1 grid gap-1.5">{shown.result.assumptions.map((a) => <li key={a}>{a}</li>)}</ul>
            </details>
          )}
        </section>
      </aside>
    </div>
  )
}

function ControlRow({ c, set }: { c: Control; set: (v: ControlValue) => void }) {
  const name = `${c.ref} ${c.label}`
  if (c.kind === 'pin') {
    const pin = c.value as PinSetting
    return (
      <div className="grid gap-1.5 text-sm">
        <span><b className="font-semibold">{c.ref}</b> <span className="text-soft">{c.label}</span></span>
        <Segmented label={name} value={pin.level} onChange={(level) => set({ ...pin, level })}
          options={[{ value: 'off', label: 'Input' }, { value: 'low', label: 'Low' }, { value: 'high', label: 'High' }, { value: 'pwm', label: 'PWM' }]} />
        {pin.level === 'pwm' && <Slider label={`${name} duty`} value={pin.duty * 100} min={1} max={99} unit="%" onChange={(v) => set({ ...pin, duty: v / 100 })} />}
      </div>
    )
  }
  if (c.kind === 'slider') {
    return (
      <div className="grid gap-1 text-sm">
        <span><b className="font-semibold">{c.ref}</b> <span className="text-soft">{c.label}</span></span>
        <Slider label={name} value={c.value as number} min={c.minimum ?? 0} max={c.maximum ?? 1} unit={c.unit} onChange={set} />
      </div>
    )
  }
  const on = c.value === true
  return (
    <div className="grid gap-1.5 text-sm">
      <span><b className="font-semibold">{c.ref}</b> <span className="text-soft">{c.label}</span></span>
      <div className="flex gap-2">
        <button role="switch" aria-checked={on} aria-label={name} className={`btn flex-1 ${on ? 'btn-on' : ''}`} onClick={() => set(!on)}>{c.names?.[on ? 1 : 0] ?? (on ? 'On' : 'Off')}</button>
        {c.kind === 'button' && <Hold label={name} set={set} />}
      </div>
    </div>
  )
}

/** Pressed only while the mouse or key is down, like a real push button. */
function Hold({ label, set }: { label: string; set: (v: boolean) => void }) {
  const down = useRef(false)
  const press = () => { if (!down.current) { down.current = true; set(true) } }
  const release = () => { if (down.current) { down.current = false; set(false) } }
  return (
    <button className="btn touch-none select-none" aria-label={`Hold ${label}`} title="Pressed only while you hold it"
      onPointerDown={(e) => { e.currentTarget.setPointerCapture(e.pointerId); press() }} onPointerUp={release} onPointerCancel={release} onBlur={release}
      onKeyDown={(e) => { if (e.key === ' ' || e.key === 'Enter') { e.preventDefault(); press() } }}
      onKeyUp={(e) => { if (e.key === ' ' || e.key === 'Enter') release() }}>Hold</button>
  )
}

function Slider({ label, value, min, max, unit, onChange }: { label: string; value: number; min: number; max: number; unit: string; onChange: (v: number) => void }) {
  return (
    <div className="flex items-center gap-2">
      <input type="range" aria-label={label} aria-valuetext={`${sig(value, 3)} ${unit}`} className="min-w-0 flex-1 accent-ink" min={min} max={max} step={(max - min) / 200} value={value} onChange={(e) => onChange(Math.min(max, Math.max(min, Number(e.target.value))))} />
      <span className="w-20 text-right font-read text-xs whitespace-nowrap">{sig(value, 3)} {unit === '%' ? '%' : prettyUnit(unit)}</span>
    </div>
  )
}
