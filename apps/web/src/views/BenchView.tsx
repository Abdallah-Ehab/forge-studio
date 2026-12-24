import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type KeyboardEvent } from 'react'
import { AssessDraft } from '@/components/AssessDraft'
import { CircuitModes } from '@/components/CircuitModes'
import { CircuitGraphs } from '@/components/CircuitGraphs'
import { Transport } from '@/components/Transport'
import { BenchPart, BenchParts, GROUND, usePartList } from '@/components/BenchParts'
import { SchematicSurface, type Editing, type SimLayer } from '@/components/SchematicSurface'
import { Reopen } from '@/components/Header'
import { Divider, usePaneSize } from '@/components/Panes'
import { addTrace, type Trace } from '@/components/Scope'
import { Icon, Segmented } from '@/components/ui'
import { seenBefore } from '@/lib/effects'
import { ApiError, errorText } from '@/lib/api'
import { cutAt, wireTarget, freeSpot, grow, isCosmetic, withPending, type Operation, type Bench, type BenchRun, type Control, type ControlValue, type Pending, type PinSetting, type Scales } from '@/lib/bench'
import { FlowModel } from '@/lib/flow'
import type { RunFrames } from '@/lib/frames'
import { LiveRun, toArgs, toFrames, type Performance } from '@/lib/live'
import { LiveCode, type CodeState } from '@/lib/livecode'
import { LiveCodePanel } from '@/components/LiveCodePanel'
import { layoutCircuit, type Route } from '@/lib/graph'
import { prettyUnit, sig, toBase } from '@/lib/units'
import { benchPlayback } from '@/state/playback'
import { api, useStudio } from '@/state/studio'
import { useUi, type Selection } from '@/state/ui'
import { defaults, mainCurrent } from './CircuitSimView'
import { SchematicView } from './SchematicView'

interface Shown {
  result: BenchRun; frames: RunFrames | null; scales: Scales | null
  /** What was done in this run, to record it. Null while it is live. */
  done: Performance | null
}
const isPwm = (v: ControlValue) => typeof v === 'object' && v.level === 'pwm'
const CHANGE_AT = 0.1 // like the server: controls move after this share of a run
const LENGTHS = [5, 20, 100, 500]
let runs = 0

/** Talks to the server. While one run is busy, only the newest value of each control waits. */
function useBench(projectId: string) {
  const [bench, setBench] = useState<Bench | null>(null)
  const [shown, setShown] = useState<Shown | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [pending, setPending] = useState<Pending>(new Map())
  const [busy, setBusy] = useState(false)
  const [damaged, setDamaged] = useState(false)
  // The drawing has changed since the last run, so that run's currents no longer belong to it.
  const [stale, setStale] = useState(false)
  const queue = useRef<{ operations: Operation[]; changes: Pending; duration: number | null; wanted: boolean; power: boolean }>({ operations: [], changes: new Map(), duration: null, wanted: false, power: false })
  const running = useRef(false)
  const alive = useRef(true)
  const latest = useRef(bench)
  latest.current = bench
  const live = useRef<LiveRun | LiveCode | null>(null)
  /** What running code shows, while it runs. */
  const [code, setCode] = useState<CodeState | null>(null)
  const [liveRate, setLiveRate] = useState<number | null>(null)
  const [version, setVersion] = useState(0)
  const [note, setNote] = useState<string | null>(null)
  /** Ends live mode, and keeps what happened as an ordinary run. */
  const stopLive = useCallback(() => {
    const run = live.current
    if (!run) return
    live.current = null
    const done = run.stop() // null for code, which only Run code can repeat
    benchPlayback.live = null
    benchPlayback.tail = run.frames?.duration ?? 0
    benchPlayback.pause()
    setLiveRate(null)
    setCode(null)
    setPending(new Map())
    setVersion((v) => v + 1)
    setShown((old) => old && { ...old, done: run.frames ? done : old.done })

  }, [])
  useEffect(() => { alive.current = true; return () => { alive.current = false; live.current?.stop(); live.current = null; benchPlayback.live = null; benchPlayback.setRun(undefined) } }, [])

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
      const { changes, duration, power } = queue.current
      // A new length is saved by an ordinary run, so that one goes first.
      const starting = power && duration === null
      queue.current = { operations: [], changes: new Map(), duration: null, wanted: power && !starting, power: power && !starting }
      const old = latest.current
      const length = old ? toBase(old.duration) : 0
      const list = [...changes].map(([control, value]) => ({ control, value }))
      try {
        const powered: Performance = { before: list, moments: [], length, powerOn: length * CHANGE_AT }
        const result = (await (starting ? api.callTool(projectId, 'bench_play', toArgs(powered))
          : api.callTool(projectId, 'bench_simulate', { changes: list, frames: true, ...(duration === null ? {} : { duration: { value: duration, unit: 'ms' } }) }))) as BenchRun
        if (!alive.current) return
        const at = result.changed_at && toBase(result.changed_at)
        const done: Performance = starting ? powered : {
          before: (old?.controls ?? []).filter((c) => changes.has(c.id)).map((c) => ({ control: c.id, value: c.value })),
          moments: at && list.length ? [{ at, changes: list }] : [], length: toBase(result.bench.duration),
        }
        latest.current = result.bench
        // Every run needs its own id, because graphs with the same id share their cursor.
        const frames = toFrames(result, `bench-${++runs}`)
        if (!queue.current.operations.length) setBench(result.bench)
        setStale(queue.current.operations.some((o) => !isCosmetic(o)))
        setShown((old) => {
          const watts = frames ? new FlowModel(layoutCircuit(result.bench.circuit), frames).peakPower() : 0
          return { result, frames, done, scales: frames ? grow(old?.scales ?? null, result.levels, watts) : (old?.scales ?? null) }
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

  /** The first board whose code Forge can run, if there is any. Its pins do what the code says. */
  const startCode = useCallback((ref: string) => {
    const now = latest.current
    if (!now) return
    live.current?.stop()
    setNote(null)
    setStale(false)
    const run: LiveCode = new LiveCode({
      ref, bench: now, call: (tool, args) => api.callTool(projectId, tool, args),
      onSamples: (frames, speed) => {
        if (live.current !== run) return
        const p = benchPlayback
        p.live = Math.min(1, Math.max(0.01, speed))
        if (p.run !== frames) p.setRun(frames)
        // The picture stays a little behind, so that it doesn't stop between two answers of the server.
        if (frames.duration - p.t > 0.5) p.seek(frames.duration - 0.1)
        p.kick()
      },
      onResult: (result, frames, state) => {
        if (live.current !== run) return
        latest.current = result.bench
        setBench(result.bench)
        setPending(run.waiting)
        setCode(state)
        setError(null)
        setShown((old) => ({ result, frames, done: null, scales: grow(old?.scales ?? null, result.levels, old?.scales?.watts ?? new FlowModel(layoutCircuit(result.bench.circuit), frames).peakPower()) }))
        setVersion((v) => v + 1)
      },
      onEnd: (why) => {
        if (live.current !== run) return
        stopLive()
        if (typeof why === 'string') setNote(why)
        else setError(errorText(why, 'The code couldn’t be run.'))
      },
    })
    live.current = run
    setLiveRate(1)
    setCode(run.state)
  }, [projectId, stopLive])
  const sendText = useCallback((text: string) => { if (live.current instanceof LiveCode) live.current.send(text) }, [])

  const startLiveRef = useRef<() => void>(() => {})
  const startLive = useCallback((first?: [string, ControlValue]) => {
    const now = latest.current
    if (!now) return
    live.current?.stop()
    const controls = new Map(now.controls.map((c) => [c.id, live.current ? (withPending(now, live.current.waiting).controls.find((x) => x.id === c.id)?.value ?? c.value) : c.value]))
    const pwm = [...controls.values(), ...(first ? [first[1]] : [])].some(isPwm)
    setNote(null)
    setStale(false)
    const run: LiveRun = new LiveRun({
      controls, pwm, clock: () => (benchPlayback.run && benchPlayback.run === run.frames ? benchPlayback.t : 0),
      play: async (args) => (await api.callTool(projectId, 'bench_play', args)) as BenchRun,
      onResult: (result, chunk, frames) => {
        if (live.current !== run) return
        setBench(result.bench)
        setPending(run.waiting)
        setError(null)
        const watts = new FlowModel(layoutCircuit(result.bench.circuit), chunk).peakPower()
        setShown((old) => ({ result, frames, done: null, scales: grow(old?.scales ?? null, result.levels, watts) }))
        setVersion((v) => v + 1)
        benchPlayback.live = run.rate
        benchPlayback.setRun(frames)
        benchPlayback.kick()
        // Without PWM there is no need for slow motion, once its effect has died out.
        if (run.pwm && run.settled && !result.bench.controls.some((c) => isPwm(c.value))) { latest.current = result.bench; startLiveRef.current() }
      },
      onEnd: (failed) => {
        if (live.current !== run) return
        stopLive()
        if (failed === null) setNote(`Live stopped by itself after ${run.pwm ? '40' : '60'} seconds.`)
        else if (failed && typeof failed === 'object' && 'bench' in failed) setShown((old) => ({ result: failed as BenchRun, frames: null, scales: old?.scales ?? null, done: null }))
        else setError(errorText(failed, 'Live mode stopped.'))
      },
    })
    live.current = run
    setLiveRate(run.rate)
    if (first) run.change(...first)
  }, [projectId, stopLive])
  startLiveRef.current = startLive
  /** Switches the power on and shows what happens. */
  const start = useCallback(() => {
    stopLive()
    setNote(null)
    queue.current.power = queue.current.wanted = true
    void pump()
  }, [pump, stopLive])
  /** Resolves to the id of the recording. */
  const record = useCallback(async (title: string, done: Performance): Promise<string> => {
    const out = (await api.callTool(projectId, 'bench_record', { title, ...toArgs(done) })) as { run: { id: string } }
    return out.run.id
  }, [projectId])

  const operate = useCallback((id: string, value: ControlValue) => {
    const run = live.current
    if (run) {
      setPending((old) => new Map(old).set(id, value))
      if (isPwm(value) && !run.pwm && run instanceof LiveRun) startLive([id, value]) // time has to go slower
      else run.change(id, value)
      return
    }
    setNote(null)
    queue.current.changes.set(id, value)
    queue.current.wanted = true
    setPending((old) => new Map(old).set(id, value))
    void pump()
  }, [pump, startLive])
  const edit = useCallback((...operations: Operation[]) => {
    stopLive()
    useUi.getState().setFollow(false) // or the agent's next step would take the drawing away
    queue.current.operations.push(...operations)
    void pump()
  }, [pump, stopLive])
  const setDuration = useCallback((ms: number) => {
    stopLive()
    queue.current.duration = ms
    queue.current.wanted = true
    void pump()
  }, [pump, stopLive])
  const open = useCallback(async (reset: boolean) => {
    stopLive()
    try {
      const next = (await api.callTool(projectId, 'bench_open', { reset })) as Bench
      if (!alive.current) return
      setBench(next)
      setStale(true) // the last run may be of another circuit
      setError(null)
      setDamaged(false)
      if (reset) { setShown(null); setPending(new Map()) }
      queue.current.wanted = true
      void pump()
    } catch (e) {
      if (!alive.current) return
      setError(errorText(e, 'Your draft wasn’t opened.'))
      setDamaged(e instanceof ApiError && e.code === 'ValidationFailed')
    }
  }, [projectId, pump, stopLive])
  /** Resolves to what went wrong, or null. */
  const apply = useCallback(async (replace: boolean): Promise<string | null> => {
    try {
      const next = (await api.callTool(projectId, 'bench_apply', { replace_newer: replace })) as Bench
      if (alive.current) setBench(next)
      return null
    } catch (e) { return errorText(e, 'The design wasn’t changed.') }
  }, [projectId])
  // Kept between renders, because effects depend on the circuit.
  const current = useMemo(() => bench && withPending(bench, pending), [bench, pending])
  return { code, startCode, sendText, liveRate, version, note, startLive, stopLive, start, record, apply, damaged, bench: current, shown, stale, error, busy, operate, edit, setDuration, open }
}

export function BenchView() {
  const projectId = useStudio((s) => s.projectId)
  if (!projectId) return null
  return <LiveBench key={projectId} projectId={projectId} />
}

function LiveBench({ projectId }: { projectId: string }) {
  const { code, startCode, sendText, liveRate, version, note, startLive, stopLive, start, record, apply, damaged, bench, shown, stale, error, busy, operate, edit, setDuration, open } = useBench(projectId)
  const width = usePaneSize('controls')
  const design = useStudio((s) => s.live.circuit)
  const { parts, reload: reloadParts } = usePartList(projectId)
  const fresh = useStudio((s) => s.live.fresh)
  const selection = useUi((s) => s.selection)
  const setSelection = useUi((s) => s.select)
  const mode = useUi((s) => s.circuitMode)
  const [piece, setPiece] = useState<{ route: Route; index: number } | null>(null)
  const [tab, setTab] = useState<'controls' | 'parts'>('controls')
  const [placing, setPlacing] = useState(false) // ground waits for a click on a pin
  const [traces, setTraces] = useState<{ volts: Trace[]; amps: Trace[] } | null>(null)
  const agentEdit = fresh.draft
  useEffect(() => { void open(false) }, [open, design, agentEdit])

  // The board whose code runs along in live mode.
  const written = useStudio((s) => s.live.code)
  const [boards, setBoards] = useState<string[]>([])
  useEffect(() => {
    let gone = false
    if (!written.length) { setBoards([]); return }
    api.callTool(projectId, 'firmware_get', {}).then((out) => {
      const found = (out as { boards: { ref: string; can_check: boolean; code: string | null; in_circuit: boolean }[] }).boards
      if (!gone) setBoards(found.filter((b) => b.can_check && b.code && b.in_circuit).map((b) => b.ref))
    }, () => undefined)
    return () => { gone = true }
  }, [projectId, written, design, agentEdit, bench?.circuit.components.length]) // eslint-disable-line
  const board = boards[0] ?? null
  const shownControls = code ? (bench?.controls ?? []).filter((c) => !(c.kind === 'pin' && c.ref === code.ref)) : (bench?.controls ?? [])
  const wanted = useUi((s) => s.liveCode)
  useEffect(() => {
    if (!wanted || !bench || busy || !boards.includes(wanted)) return
    useUi.getState().set({ liveCode: null })
    startCode(wanted)
  }, [wanted, bench, busy, boards, startCode])

  const frames = shown?.frames ?? null
  const circuit = bench?.circuit
  // What the agent built while the user was elsewhere draws itself when they come back. Their own changes don't.
  const [intro, setIntro] = useState<boolean | null>(null)
  useLayoutEffect(() => {
    if (!circuit) return
    const known = seenBefore(projectId, circuit)
    setIntro((old) => old ?? !known)
  }, [circuit, projectId])
  /** What just arrived: from the agent's work on this draft, or on the design that the draft follows. */
  const same = !bench?.changes.length
  const arrived = useMemo(() => Object.fromEntries(Object.entries(fresh).flatMap(([key, at]) =>
    key.startsWith('draft:') ? [[key.slice(6), at] as const] : same && !(`draft:${key}` in fresh) ? [[key, at] as const] : [])), [fresh, same])
  const looking = mode === 'design' && !!bench?.changes.length // at the design instead of the draft
  useEffect(() => { if (looking) { setIntro(false); stopLive() } }, [looking, stopLive])
  useEffect(() => { useUi.getState().set({ draft: circuit ?? null }) }, [circuit])
  useEffect(() => () => useUi.getState().set({ draft: null }), [])
  const pwm = !!bench?.controls.some((c) => c.kind === 'pin' && (c.value as PinSetting).level === 'pwm')
  useEffect(() => {
    if (!frames || liveRate !== null) return
    const p = benchPlayback
    // PWM repeats the settled half. Anything else stays at its end, with current still flowing.
    p.tail = pwm ? frames.duration / 2 : frames.duration
    p.setRun(frames)
    if (shown?.done?.powerOn !== undefined) { p.seek(0); return }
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
    run: frames, version, playback: benchPlayback, checks: shown.result.checks.filter((c) => !c.passed),
    options: { range: shown.scales.volts, fullScale: shown.scales.amps, power: shown.scales.watts, hot: new Set(shown.result.checks.filter((c) => !c.passed).flatMap((c) => c.refs)) },
  } : undefined), [frames, shown, stale, version])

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
  }, [switches, operate, frames, scope, setSelection])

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
    if (looking || (e.target as HTMLElement).closest('input, select, textarea, dialog')) return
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

  if (!bench || !circuit) {
    if (!error) return <p className="p-8 text-soft">Opening the circuit…</p>
    return (
      <div className="flex h-full flex-col">
        <div className="flex flex-wrap items-center gap-x-4 gap-y-1 border-b border-edge bg-panel px-3 py-1.5 text-sm text-soft">
          <CircuitModes /><span>The circuit can’t be changed here. {error}</span>
          {damaged && <button className="btn" onClick={() => void open(true)} title="The unreadable draft is kept as a file in the project’s electronics folder">Set this draft aside and start from the design</button>}
        </div>
        <div className="min-h-0 flex-1"><SchematicView /></div>
      </div>
    )
  }
  const discard = () => { setSelection(null); setPiece(null); setPlacing(false); void open(true) }
  const trouble = error ?? shown?.result.error ?? null
  const problems = error ? [] : (shown?.result.problems ?? [])
  return (
    <div className="flex h-full outline-none" tabIndex={-1} onKeyDown={onKey} data-testid="bench" data-busy={busy}>
      <div className="@container flex min-h-0 min-w-0 flex-1 flex-col">
        <div className="flex flex-wrap items-center gap-x-4 gap-y-1 border-b border-edge bg-panel px-3 py-1.5 text-sm text-soft">
          <CircuitModes />
          {!looking && <span className="flex gap-1.5">
            <button className="btn" disabled={!bench.can_undo} onClick={() => edit({ op: 'undo' })} aria-label="Undo" title="Undo (Ctrl+Z)"><Icon name="undo" /></button>
            <button className="btn" disabled={!bench.can_redo} onClick={() => edit({ op: 'redo' })} aria-label="Redo" title="Redo (Ctrl+Y)"><Icon name="redo" /></button>
            <button className="btn" disabled={!part} onClick={() => part && edit({ op: 'rotate', ref: part.ref })} title="Turn the selected part (R)"><Icon name="turn" />Turn</button>
            <button className="btn" disabled={!part} onClick={remove} title="Delete the selected part (Delete)"><Icon name="bin" />Delete</button>
            <button className="btn" disabled={!wire} onClick={cut} title="Cut the selected piece of wire (Delete)"><Icon name="cut" />Cut wire</button>
          </span>}
          {!looking && !!circuit.nets.length && <RunBar live={liveRate} busy={busy} done={stale ? null : (shown?.done ?? null)} start={start} record={record} code={board} toggleLive={() => { if (liveRate !== null) stopLive(); else if (board) startCode(board); else startLive() }} />}
          {!looking && <AssessDraft disabled={!circuit.components.length} />}
        </div>
        <DraftBar bench={bench} busy={busy} looking={looking} apply={apply} discard={discard} />
        {looking ? <div className="min-h-0 flex-1"><SchematicView /></div> : <>
        <div className={`relative min-h-24 flex-1 ${placing ? 'cursor-crosshair' : ''}`}>{placing && <p role="status" className="pointer-events-none absolute top-3 left-1/2 z-10 -translate-x-1/2 rounded border border-beam bg-panel px-3 py-1.5 text-sm">Click the pin or wire to connect to ground. Esc cancels.</p>}<SchematicSurface circuit={circuit} selection={selection} onSelect={onSelect} sim={sim} operable={operable} editing={editing} fresh={arrived} intro={intro ?? false} /></div>
        {frames && scope && (
          <>
            {liveRate === null ? <Transport playback={benchPlayback} /> : <LiveClock rate={liveRate} code={!!code} />}
            {note && <p role="status" className="border-t border-edge bg-panel px-3 py-1 text-sm text-soft">{note}</p>}
            <CircuitGraphs id="graphs" run={frames} version={version} scope={scope} onScope={setTraces} playback={benchPlayback} follow={liveRate === null ? undefined : liveRate * 5} />
          </>
        )}
        </>}
      </div>
      {!looking && <><Divider id="controls" label="Width of the controls" axis="x" sizes="after" min={200} rest={260} />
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
        {code && <LiveCodePanel state={code} send={sendText} />}
        {part && <BenchPart projectId={projectId} key={`${part.ref} ${JSON.stringify(part.value)}`} c={part} circuit={circuit} library={parts} edit={edit} />}
        <div role="tablist" aria-label="Side panel" className="flex border-b border-edge text-sm">
          {(['controls', 'parts'] as const).map((t) => <button key={t} role="tab" aria-selected={tab === t} onClick={() => setTab(t)} className={`relative flex-1 py-2 ${tab === t ? 'tab-lit font-semibold' : 'text-soft hover:text-ink'}`}>{t === 'controls' ? 'Controls' : 'Add parts'}</button>)}
        </div>
        {tab === 'parts' ? <BenchParts projectId={projectId} parts={parts} onAdd={add} onChanged={reloadParts} placing={placing} /> : <section className="grid gap-4 p-3">
          {shownControls.length ? shownControls.map((c) => <ControlRow key={c.id} c={c} set={(v) => operate(c.id, v)} />)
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
      </aside></>}
    </div>
  )
}

/** Starts runs, live mode and recordings. */
function RunBar({ live, code, busy, done, start, record, toggleLive }: {
  live: number | null; code: string | null; busy: boolean; done: Performance | null; start: () => void; toggleLive: () => void
  record: (title: string, done: Performance) => Promise<string>
}) {
  const [saving, setSaving] = useState<{ title: string; done: Performance; sending: boolean; error: string | null } | null>(null)
  const [saved, setSaved] = useState<string | null>(null)
  useEffect(() => { setSaved(null) }, [done])
  const save = async () => {
    if (!saving?.title.trim() || saving.sending) return
    setSaving({ ...saving, sending: true, error: null })
    try {
      const id = await record(saving.title.trim(), saving.done)
      setSaving(null)
      setSaved(id)
    } catch (e) { setSaving({ ...saving, sending: false, error: errorText(e, 'The recording wasn’t saved.') }) }
  }
  const time = () => new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
  return (
    <div className="ml-auto flex flex-wrap items-center gap-1.5">
      <button className="btn btn-main" disabled={busy} onClick={start} title="Switch the power on and watch what happens"><Icon name="play" />Run</button>
      <button className={`btn ${live === null ? '' : 'btn-on'}`} aria-pressed={live !== null} disabled={busy && live === null} onClick={toggleLive} title={code ? `Runs the code of ${code} together with the circuit. Press switches meanwhile` : 'Time keeps going. Press switches and see the signals change'}><Icon name="loop" />{live !== null ? 'Stop live' : code ? 'Live with code' : 'Live'}</button>
      {saving ? (
        <form className="flex items-center gap-1.5" onSubmit={(e) => { e.preventDefault(); void save() }}>
          <input className="field w-44 py-1" aria-label="Name of the recording" autoFocus maxLength={80} value={saving.title} onChange={(e) => setSaving({ ...saving, title: e.target.value })} />
          <button className="btn btn-main" disabled={saving.sending || !saving.title.trim()}>{saving.sending ? 'Saving…' : 'Save'}</button>
          <button type="button" className="btn" disabled={saving.sending} onClick={() => setSaving(null)}>Cancel</button>
          {saving.error && <span role="alert" className="text-bad">{saving.error}</span>}
        </form>
      ) : saved ? (
        <span role="status" className="flex items-center gap-1.5 text-good"><Icon name="check" />Saved
          <button className="underline underline-offset-3" onClick={() => useUi.getState().set({ circuitMode: 'runs', spiceRun: saved })}>Show it</button></span>
      ) : <button className="btn" disabled={!done || live !== null || busy} onClick={() => done && setSaving({ title: `My run, ${time()}`, done, sending: false, error: null })} title="Keep this run, to replay it later under Recordings">Save as recording</button>}
    </div>
  )
}

function LiveClock({ rate, code }: { rate: number; code: boolean }) {
  const time = useRef<HTMLSpanElement>(null)
  useEffect(() => benchPlayback.onReadout((t) => { if (time.current) time.current.textContent = benchPlayback.live === null ? 'starting…' : rate < 1 ? `${(t * 1000).toFixed(1)} ms` : `${t.toFixed(1)} s` }), [rate])
  return (
    <p className="flex items-center gap-3 border-t border-edge bg-panel px-3 py-2 text-sm text-soft" data-testid="live">
      <span className="font-semibold text-good">Live</span><span ref={time} data-testid="live-time" className="w-20 font-read text-xs" />
      <span>{rate < 1 ? `Slow motion, because PWM is fast: 1 s here is ${Math.round(rate * 1000)} ms.` : code ? 'The code is running. Press a button or move a slider.' : 'Press a switch or move a slider, and watch the graphs.'}</span>
    </p>
  )
}

const EARLY = ['INTAKE', 'REQUIREMENTS', 'CONCEPT']

/** Says that the draft differs from the design, and how to keep or drop the difference. */
function DraftBar({ bench, busy, looking, apply, discard }: { bench: Bench; busy: boolean; looking: boolean; apply: (replace: boolean) => Promise<string | null>; discard: () => void }) {
  const project = useStudio((s) => s.live.project)
  const pending = useStudio((s) => s.live.pending)
  const [asking, setAsking] = useState<'discard' | 'replace' | null>(null)
  const [reopening, setReopening] = useState(false)
  const empty = useStudio((s) => s.live.circuit.components.length === 0)
  const [sending, setSending] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [saved, setSaved] = useState(false)
  const count = bench.changes.length
  useEffect(() => { if (count) setSaved(false); else setError(null) }, [count])
  const send = async () => {
    setAsking(null)
    setSending(true)
    const problem = await apply(bench.design_changed)
    setSending(false)
    setError(problem)
    setSaved(!problem)
  }
  if (!count) return saved ? <p role="status" className="flex items-center gap-1.5 border-b border-edge bg-panel px-3 py-1.5 text-sm text-good"><Icon name="check" />Your draft is now the design. Earlier simulations no longer count for it.</p> : null
  const wait = pending ? 'Answer the approval that is waiting first.' : project && EARLY.includes(project.stage) ? 'You can use it as the design once the concept is approved.' : null
  // A new project, or an example: there is no design to compare with yet, so nothing has to be decided.
  const away = <button className="btn" disabled={sending} onClick={() => { if (asking === 'discard') { setAsking(null); discard() } else setAsking('discard') }}>{asking === 'discard' ? 'Throw away my changes?' : 'Throw away'}</button>
  if (empty && wait && !pending) return (
    <section aria-label="Draft" className="flex items-center gap-4 border-b border-edge bg-panel px-3 py-1.5 text-sm text-soft">
      <p>This circuit is your draft. It can become the design once a concept is approved.</p>{project && !project.approved_gates.G1 && <button className="btn" title="The concept is your own then, and this becomes a project with only a circuit" onClick={() => void api.startByHand(project.id, 'circuit').catch((e) => setError(errorText(e, 'That didn’t work.')))}>Go on without an agent</button>}{error && <span role="alert" className="text-bad">{error}</span>}<span className="ml-auto" onBlur={() => setAsking(null)}>{away}</span>
    </section>
  )
  const use = () => {
    if (bench.design_changed && asking !== 'replace') { setAsking('replace'); return }
    if (project?.approved_gates.G2) { setAsking(null); setReopening(true); return }
    void send()
  }
  return (
    <section aria-label="Draft" className="border-b border-warn/60 bg-raised px-3 py-1.5 text-sm">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-1.5">
        <p className="font-semibold">{looking ? 'This is the design, without your changes.' : 'You have changes that aren’t in the design yet.'}</p>
        <button className="underline underline-offset-3" onClick={() => useUi.getState().set({ circuitMode: looking ? 'edit' : 'design' })}>{looking ? 'Back to my draft' : 'Show the design'}</button>
        <span className="ml-auto flex flex-wrap gap-1.5" onBlur={() => setAsking(null)}>
          {away}
          <button className="btn btn-main" disabled={busy || sending || !!wait} onClick={use}>{asking === 'replace' ? 'Replace the newer design?' : 'Use as the design'}</button>
        </span>
      </div>
      {bench.design_changed && <p className="mt-1 text-warn">The design has changed since you started this draft. Using your draft undoes those newer changes.</p>}
      {wait && <p className="mt-1 text-soft">{wait}</p>}
      {error && <p role="alert" className="mt-1 text-bad">{error}</p>}
      <details className="mt-1 text-soft"><summary>{count === 1 ? '1 difference' : `${count} differences`}</summary>
        <ul className="mt-1 grid max-h-40 gap-0.5 overflow-y-auto">{bench.changes.map((c) => <li key={c}>{c}</li>)}</ul>
      </details>
      {reopening && <Reopen gate="G2" onClose={() => setReopening(false)} onDone={() => void send()} />}
    </section>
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
          options={[{ value: 'off', label: 'Input' }, { value: 'pullup', label: 'Pull-up' }, { value: 'low', label: 'Low' }, { value: 'high', label: 'High' }, { value: 'pwm', label: 'PWM' }]} />
        {pin.level === 'pwm' && <Slider label={`${name} duty`} value={pin.duty * 100} min={1} max={99} unit="%" onChange={(v) => set({ ...pin, duty: v / 100 })} />}
      </div>
    )
  }
  if (c.kind === 'slider') {
    return (
      <div className="grid gap-1 text-sm">
        <span><b className="font-semibold">{c.ref}</b> <span className="text-soft">{c.label}{c.reading && ', which only code notices'}</span></span>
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
