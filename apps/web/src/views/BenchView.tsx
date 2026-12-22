import { useCallback, useEffect, useMemo, useRef, useState, type KeyboardEvent } from 'react'
import { CircuitGraphs } from '@/components/CircuitGraphs'
import { BenchPart, BenchParts, GROUND, usePartList } from '@/components/BenchParts'
import { SchematicSurface, type Editing, type SimLayer } from '@/components/SchematicSurface'
import { Divider, usePaneSize } from '@/components/Panes'
import { addTrace, type Trace } from '@/components/Scope'
import { Empty, Icon, Segmented } from '@/components/ui'
import { errorText } from '@/lib/api'
import { cutAt, wireTarget, freeSpot, grow, isCosmetic, withPending, type Operation, type Bench, type BenchRun, type Control, type ControlValue, type Pending, type PinSetting, type Scales } from '@/lib/bench'
import { FlowModel } from '@/lib/flow'
import { RunFrames } from '@/lib/frames'
import { layoutCircuit, type Route } from '@/lib/graph'
import { prettyUnit, sig, toBase } from '@/lib/units'
import { benchPlayback } from '@/state/playback'
import { api, useStudio } from '@/state/studio'
import type { Selection } from '@/state/ui'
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
  // The drawing has changed since the last run, so that run's currents no longer belong to it.
  const [stale, setStale] = useState(false)
  const queue = useRef<{ operations: Operation[]; changes: Pending; duration: number | null; wanted: boolean }>({ operations: [], changes: new Map(), duration: null, wanted: false })
  const running = useRef(false)
  const alive = useRef(true)
  useEffect(() => { alive.current = true; return () => { alive.current = false; benchPlayback.setRun(undefined) } }, [])

  const pump = useCallback(async () => {
    if (running.current) return
    running.current = true
    setBusy(true)
    while ((queue.current.wanted || queue.current.operations.length) && alive.current) {
      if (queue.current.operations.length) {
        const operations = queue.current.operations
        queue.current.operations = []
        try {
          const next = (await api.callTool(projectId, 'bench_edit', { operations })) as Bench
          if (!alive.current) return
          setBench(next)
          setError(null)
          if (!operations.every(isCosmetic)) { queue.current.wanted = true; setStale(true) }
        } catch (e) {
          if (!alive.current) return
          setError(errorText(e, 'That change wasn’t made.'))
          setBench((b) => b && { ...b, circuit: { ...b.circuit } }) // puts a dragged part back
          break
        }
        continue
      }
      const { changes, duration } = queue.current
      queue.current = { operations: [], changes: new Map(), duration: null, wanted: false }
      try {
        const result = (await api.callTool(projectId, 'bench_simulate', {
          changes: [...changes].map(([control, value]) => ({ control, value })), frames: true,
          ...(duration === null ? {} : { duration: { value: duration, unit: 'ms' } }),
        })) as BenchRun
        if (!alive.current) return
        const frames = toFrames(result)
        if (!queue.current.operations.length) setBench(result.bench)
        setStale(queue.current.operations.some((o) => !isCosmetic(o)))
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
  const edit = useCallback((...operations: Operation[]) => {
    queue.current.operations.push(...operations)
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
  return { bench: bench && withPending(bench, pending), shown, stale, error, busy, operate, edit, setDuration, open }
}

export function BenchView() {
  const projectId = useStudio((s) => s.projectId)
  if (!projectId) return null
  return <LiveBench key={projectId} projectId={projectId} />
}

function LiveBench({ projectId }: { projectId: string }) {
  const { bench, shown, stale, error, busy, operate, edit, setDuration, open } = useBench(projectId)
  const width = usePaneSize('controls')
  const design = useStudio((s) => s.live.circuit)
  const parts = usePartList(projectId)
  const [selection, setSelection] = useState<Selection | null>(null)
  const [piece, setPiece] = useState<{ route: Route; index: number } | null>(null)
  const [tab, setTab] = useState<'controls' | 'parts'>('controls')
  const [sure, setSure] = useState(false)
  const [placing, setPlacing] = useState(false) // ground waits for a click on a pin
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

  const scope = useMemo(() => {
    if (!circuit || !frames) return null
    const there = (list: Trace[]) => list.filter((t) => frames.index.has(t.channel)) // a wire may be gone
    const own = traces && { volts: there(traces.volts), amps: there(traces.amps) }
    return own && (own.volts.length || own.amps.length || !(traces.volts.length || traces.amps.length)) ? own : defaults(circuit, frames)
  }, [traces, circuit, frames])
  const sim = useMemo((): SimLayer | undefined => (frames && shown?.scales && !stale ? {
    run: frames, version: 0, playback: benchPlayback, checks: shown.result.checks.filter((c) => !c.passed),
    options: { range: shown.scales.volts, fullScale: shown.scales.amps, power: shown.scales.watts, hot: new Set(shown.result.checks.filter((c) => !c.passed).flatMap((c) => c.refs)) },
  } : undefined), [frames, shown, stale])

  const switches = useMemo(() => new Map(bench?.controls.filter((c) => c.kind === 'switch' || c.kind === 'button').map((c) => [c.ref, c])), [bench?.controls])
  const operable = useMemo(() => new Set(switches.keys()), [switches])
  const onSelect = useCallback((s: Selection | null, wire?: { route: Route; index: number }) => {
    setSelection(s)
    setPiece(wire ?? null)
    const control = s?.kind === 'component' ? switches.get(s.id) : undefined
    if (control) { operate(control.id, control.value !== true); return }
    if (!s || !frames || !scope) return
    const volt = `V(${s.id})`
    const main = s.kind === 'component' ? mainCurrent(s.id, frames) : undefined
    if (s.kind === 'net' && frames.index.has(volt)) setTraces({ ...scope, volts: addTrace(scope.volts, volt) })
    else if (main) setTraces({ ...scope, amps: addTrace(scope.amps, main) })
  }, [switches, operate, frames, scope])

  const surface = useRef<{ centre: () => { x: number; y: number }; layout: ReturnType<typeof layoutCircuit> } | null>(null)
  const editing = useMemo((): Editing => ({
    surface, cutting: piece?.index ?? null,
    onMove: (ref, at) => edit({ op: 'move', ref, x: at.x / 20, y: at.y / 20 }),
    onConnect: (a, b) => { setPiece(null); edit({ op: 'connect', a, b }) },
    onPick: placing ? (pin) => { setPlacing(false); edit({ op: 'ground', pin }) } : undefined,
    onDrop: (part_id, at) => {
      if (part_id !== GROUND) { edit({ op: 'add', part_id, x: Math.round(at.x / 10) / 2, y: Math.round(at.y / 10) / 2 }); return }
      const target = surface.current && wireTarget(surface.current.layout, at, '', 30)
      if (target) edit({ op: 'ground', pin: target.pin })
      setPlacing(!target)
    },
  }), [edit, piece, placing])
  const add = (part_id: string) => {
    if (part_id === GROUND) { setPlacing(!placing); return }
    const s = surface.current
    const at = s ? freeSpot(s.layout, s.centre()) : { x: 0, y: 0 }
    edit({ op: 'add', part_id, x: at.x / 20, y: at.y / 20 })
  }
  const part = selection?.kind === 'component' ? circuit?.components.find((c) => c.ref === selection.id) : undefined
  // The wire may have been redrawn since it was picked.
  const wire = piece && selection?.kind === 'net' && circuit?.nets.includes(piece.route.net) ? cutAt(piece.route, piece.route.pieces[piece.index]!) : null
  const cut = () => { if (wire) { edit(wire); setPiece(null); setSelection(null) } }
  const remove = () => { if (part) { edit({ op: 'remove', ref: part.ref }); setSelection(null) } }
  const onKey = (e: KeyboardEvent) => {
    if ((e.target as HTMLElement).closest('input, select, textarea')) return
    const key = e.key.toLowerCase()
    const command = e.ctrlKey || e.metaKey
    if (key === 'delete' || key === 'backspace') { if (wire) cut(); else remove() }
    else if (command && key === 'z' && !e.shiftKey) { if (bench?.can_undo) edit({ op: 'undo' }) }
    else if (command && (key === 'y' || key === 'z')) { if (bench?.can_redo) edit({ op: 'redo' }) }
    else if (key === 'r' && !command && part) edit({ op: 'rotate', ref: part.ref })
    else if (key === 'escape') { setSelection(null); setPiece(null); setPlacing(false) }
    else return
    e.preventDefault()
  }

  if (!bench || !circuit) return error ? <Empty title="The live circuit isn’t available">{error}</Empty> : <p className="p-8 text-soft">Copying the circuit…</p>
  const trouble = error ?? shown?.result.error ?? null
  const problems = error ? [] : (shown?.result.problems ?? [])
  return (
    <div className="flex h-full outline-none" tabIndex={-1} onKeyDown={onKey} data-testid="bench" data-busy={busy}>
      <div className="flex min-h-0 min-w-0 flex-1 flex-col">
        <div className="flex flex-wrap items-center gap-x-4 gap-y-1 border-b border-edge bg-panel px-3 py-1.5 text-sm text-soft">
          <span className="flex gap-1.5">
            <button className="btn" disabled={!bench.can_undo} onClick={() => edit({ op: 'undo' })} aria-label="Undo" title="Undo (Ctrl+Z)"><Icon name="undo" /></button>
            <button className="btn" disabled={!bench.can_redo} onClick={() => edit({ op: 'redo' })} aria-label="Redo" title="Redo (Ctrl+Y)"><Icon name="redo" /></button>
            <button className="btn" disabled={!part} onClick={() => part && edit({ op: 'rotate', ref: part.ref })} title="Turn the selected part (R)"><Icon name="turn" />Turn</button>
            <button className="btn" disabled={!part} onClick={remove} title="Delete the selected part (Delete)"><Icon name="bin" />Delete</button>
            <button className="btn" disabled={!wire} onClick={cut} title="Cut the selected piece of wire (Delete)"><Icon name="cut" />Cut wire</button>
          </span>
          <span>A copy to play with. The design doesn’t change.</span>
          {bench.design_changed && <span className="text-warn">The design has changed since.</span>}
          <button className="btn ml-auto" onBlur={() => setSure(false)} onClick={() => { if (bench.can_undo && !sure) { setSure(true); return } setSure(false); setSelection(null); setPiece(null); void open(true) }}><Icon name="history" />{sure ? 'Throw away my changes?' : 'Start over'}</button>
        </div>
        <div className={`relative min-h-24 flex-1 ${placing ? 'cursor-crosshair' : ''}`}>{placing && <p role="status" className="pointer-events-none absolute top-3 left-1/2 z-10 -translate-x-1/2 rounded border border-beam bg-panel px-3 py-1.5 text-sm">Click the pin or wire to connect to ground. Esc cancels.</p>}<SchematicSurface circuit={circuit} selection={selection} onSelect={onSelect} sim={sim} operable={operable} editing={editing} /></div>
        {frames && scope && (
          <CircuitGraphs id="graphs" run={frames} version={0} scope={scope} onScope={setTraces} playback={benchPlayback} />
        )}
      </div>
      <Divider id="controls" label="Width of the controls" axis="x" sizes="after" min={200} rest={260} />
      <aside aria-label="Controls" style={{ width }} className="flex min-h-0 w-[260px] max-w-[70%] shrink-0 flex-col overflow-y-auto border-l border-edge bg-panel">
        <section aria-label="Problems" className="border-b border-edge p-3 text-sm" aria-live="polite">
          {trouble || problems.length ? (
            <>
              <h3 className="flex items-center gap-1.5 font-semibold text-bad"><Icon name="warn" />{trouble ?? (problems.length === 1 ? '1 problem' : `${problems.length} problems`)}</h3>
              <ul className="mt-1 grid gap-1.5">{problems.map((p) => <li key={p}>{p}</li>)}</ul>
            </>
          ) : shown ? frames && <p className="flex items-center gap-1.5 text-good"><Icon name="check" />No limits exceeded</p> : <p className="text-soft">Simulating…</p>}
          {!!shown?.result.unfinished.length && (
            <div className="mt-2 text-warn"><h3 className="font-semibold">Not finished</h3>
              <ul className="mt-1 grid gap-1 text-soft">{shown.result.unfinished.slice(0, 6).map((u) => <li key={u}>{u}</li>)}</ul>
              {shown.result.unfinished.length > 6 && <p className="mt-1 text-soft">and {shown.result.unfinished.length - 6} more</p>}
            </div>
          )}
        </section>
        {part && <BenchPart key={`${part.ref} ${JSON.stringify(part.value)}`} c={part} circuit={circuit} library={parts} edit={edit} />}
        <div role="tablist" aria-label="Side panel" className="flex border-b border-edge text-sm">
          {(['controls', 'parts'] as const).map((t) => <button key={t} role="tab" aria-selected={tab === t} onClick={() => setTab(t)} className={`relative flex-1 py-2 ${tab === t ? 'tab-lit font-semibold' : 'text-soft hover:text-ink'}`}>{t === 'controls' ? 'Controls' : 'Add parts'}</button>)}
        </div>
        {tab === 'parts' ? <BenchParts parts={parts} onAdd={add} placing={placing} /> : <section className="grid gap-4 p-3">
          {bench.controls.length ? bench.controls.map((c) => <ControlRow key={c.id} c={c} set={(v) => operate(c.id, v)} />)
            : <p className="text-sm text-soft">{circuit.components.length ? 'This circuit has nothing to operate.' : 'Start with “Add parts”: a supply, a resistor, an LED and a ground make a first circuit.'}</p>}
        </section>}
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
      <input type="range" aria-label={label} aria-valuetext={`${sig(value, 3)} ${unit}`} className="min-w-0 flex-1 accent-beam" min={min} max={max} step={(max - min) / 200} value={value} onChange={(e) => onChange(Math.min(max, Math.max(min, Number(e.target.value))))} />
      <span className="w-20 text-right font-read text-xs whitespace-nowrap">{sig(value, 3)} {unit === '%' ? '%' : prettyUnit(unit)}</span>
    </div>
  )
}
