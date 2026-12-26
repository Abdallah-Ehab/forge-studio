import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { FloorScene, FollowCamera, Sight, Track, type Places } from '@/components/FloorScene'
import { ControlRow } from '@/components/Controls'
import { FlightScene, FlyingPanel, RemoteControl } from '@/components/Flying'
import { FloorPad } from '@/components/FloorPad'
import { useKeyboard } from '@/components/Keyboard'
import { LiveCodePanel } from '@/components/LiveCodePanel'
import { Divider, GraphStack, usePaneSize } from '@/components/Panes'
import { Instances, makeSharedView, Stage3D, type SharedView, type Tone } from '@/components/Scene3D'
import { Scope } from '@/components/Scope'
import { Empty, Icon, Segmented } from '@/components/ui'
import { ThingsPanel, ThingsScene } from '@/components/Things'
import { WheelForm } from '@/components/Wheels'
import { ApiError, errorText } from '@/lib/api'
import type { Control, ControlValue } from '@/lib/bench'
import type { RunFrames } from '@/lib/frames'
import { atRest, FLIGHT_BACK, sticksOf } from '@/lib/flight'
import { atStart, floorBounds, Odometer, placed, RESTART, speedAt, type Floor, type FloorOut } from '@/lib/floor'
import { assemblyBounds, Kinematics } from '@/lib/kinematics'
import { humanize } from '@/lib/labels'
import { LiveMachine, linkText, type FloorSaved, type Link, type Machine, type MachineJoint, type MachineState } from '@/lib/machine'
import { withThings, type Thing } from '@/lib/things'
import { floorWithPlaces, MOST_FAR } from '@/lib/track'
import { si, sig, toBase } from '@/lib/units'
import { drives, forwards, mountOf, standOf } from '@/lib/wheels'
import { machinePlayback } from '@/state/playback'
import { api, useStudio } from '@/state/studio'
import type { Assembly, Part } from '@/types/forge'
import { Driver } from './MotionView'
import type { Group } from 'three'

const none = {}
const noControls: Control[] = []
const noThings: Thing[] = []
const noTones = new Map<string, Tone>()

/** The whole machine live: code, circuit and moving parts, while the user presses the buttons. */
export function MachineView({ modes }: { modes: ReactNode }) {
  const projectId = useStudio((s) => s.projectId)
  const assembly = useStudio((s) => s.live.assembly)
  if (!projectId || !assembly?.instances.length) {
    return (
      <div className="flex h-full flex-col"><div className="border-b border-edge bg-panel px-3 py-1.5">{modes}</div>
        <div className="min-h-0 flex-1"><Empty title="Nothing to move yet">When the project has 3D parts with joints and motors, they move here, driven by the circuit and its code.</Empty></div></div>
    )
  }
  return <Live key={projectId} projectId={projectId} assembly={assembly} modes={modes} />
}

function useMachine(projectId: string, assembly: Assembly) {
  const [machine, setMachine] = useState<Machine | null>(null)
  const [state, setState] = useState<MachineState | null>(null)
  const [frames, setFrames] = useState<{ motion: RunFrames; circuit: RunFrames } | null>(null)
  const [version, setVersion] = useState(0)
  const [running, setRunning] = useState<'no' | 'starting' | 'yes'>('no')
  const [error, setError] = useState<string | null>(null)
  const [note, setNote] = useState<string | null>(null)
  const live = useRef<LiveMachine | null>(null)
  const alive = useRef(true)
  /** Before it stops, keys that are down let go, so that the draft doesn't keep a stick at its end. */
  const letGo = useRef<() => void>(() => undefined)

  const stop = useCallback(() => {
    if (live.current) letGo.current()
    live.current?.stop()
    live.current = null
    machinePlayback.live = null
    machinePlayback.pause()
    if (alive.current) setRunning('no')
  }, [])
  useEffect(() => { alive.current = true; return () => { alive.current = false; stop(); machinePlayback.setRun(undefined) } }, [stop])

  // Everything that a run is made of. After a change the old run says nothing any more.
  const design = useStudio((s) => s.live.circuit)
  const code = useStudio((s) => s.live.code)
  const draft = useStudio((s) => s.live.fresh.draft)
  const asked = useRef(0)
  const look = useCallback(async (): Promise<Machine | null> => {
    const mine = ++asked.current // an older answer may come later, and mustn't replace this one
    try {
      const found = (await api.callTool(projectId, 'machine_get', {})) as Machine
      if (alive.current && mine === asked.current) { setMachine(found); setError(null) }
      return found
    } catch (e) { if (alive.current && mine === asked.current) { setMachine(null); setError(errorText(e, 'The machine wasn’t read.')) }; return null }
  }, [projectId])
  useEffect(() => { stop(); void look() }, [look, stop, design, code, draft, assembly])

  const start = useCallback((useCode: boolean) => {
    live.current?.stop()
    setNote(null)
    setError(null)
    setState(null)
    setFrames(null)
    machinePlayback.setRun(undefined)
    setRunning('starting')
    const run: LiveMachine = new LiveMachine({
      useCode, call: (tool, args) => api.callTool(projectId, tool, args),
      onSamples: (motion, speed) => {
        if (live.current !== run) return
        const p = machinePlayback
        p.live = Math.min(1, Math.max(0.01, speed))
        if (p.run !== motion) { p.setRun(motion); setFrames({ motion, circuit: run.circuit! }); setRunning('yes') }
        // The picture stays a little behind, so that it doesn't stop between two answers of the server.
        if (motion.duration - p.t > 0.5) p.seek(motion.duration - 0.1)
        p.kick()
      },
      onState: (next) => { if (live.current === run) { setState(next); setVersion((v) => v + 1) } },
      onKept: () => { if (alive.current && !live.current) void look() },
      onEnd: (why) => {
        if (live.current !== run) return
        stop()
        if (typeof why === 'string') setNote(why)
        else setError(errorText(why, 'The machine couldn’t be started.'))
      },
    })
    live.current = run
  }, [projectId, stop, look])
  const operate = useCallback((id: string, value: ControlValue, each = false) => live.current?.change(id, value, each), [])
  const send = useCallback((text: string) => live.current?.send(text), [])
  /** Resolves to what went wrong, or null. */
  const link = useCallback(async (args: { links?: Link[]; remove?: string[] }): Promise<string | null> => {
    stop()
    try {
      setMachine((await api.callTool(projectId, 'machine_link', args)) as Machine)
      return null
    } catch (e) { return errorText(e, 'The link wasn’t saved.') }
  }, [projectId, stop])
  /** Without wheels and the rest of a floor, the server fills in what is usual. */
  const saveFloor = useCallback(async (floor: Floor | Pick<Floor, 'wheels' | 'rests'> | null, revision: string): Promise<FloorSaved> => {
    try {
      const next = (await api.callTool(projectId, 'machine_floor', { floor, revision })) as Machine
      stop()
      if (alive.current) setMachine(next)
      return 'saved'
    } catch (e) { return e instanceof ApiError && e.code === 'Conflict' ? 'conflict' : { error: errorText(e, 'The floor wasn’t saved.') } }
  }, [projectId, stop])
  /** Resolves to what went wrong, or null. */
  const saveThings = useCallback(async (things: Thing[], revision: string): Promise<string | null> => {
    try {
      const next = (await api.callTool(projectId, 'machine_things', { things, revision })) as Machine
      stop()
      if (alive.current) setMachine(next)
      return null
    } catch (e) {
      if (!(e instanceof ApiError && e.code === 'Conflict')) return errorText(e, 'The things weren’t saved.')
      await look()
      return 'Somebody else, such as your agent, has just changed the things. Look at them and try again.'
    }
  }, [projectId, stop, look])
  return { machine, state, frames, version, running, error, note, start, stop, operate, send, link, look, saveFloor, saveThings, letGo }
}

function Live({ projectId, assembly, modes }: { projectId: string; assembly: Assembly; modes: ReactNode }) {
  const { machine, state, frames, version, running, error, note, start, stop, operate, send, link, look, saveFloor, saveThings, letGo } = useMachine(projectId, assembly)
  const [shared] = useState<SharedView>(makeSharedView)
  const [fitKey, setFitKey] = useState(0)
  const [byHand, setByHand] = useState(false)
  const [chosen, setFollow] = useState<boolean | null>(null)
  const [places, setPlaces] = useState<Places>({})
  const [editing, setEditing] = useState<{ given: FloorOut; revision: string } | null>(null)
  const parts = useStudio((s) => s.live.parts)
  const floor = machine?.floor?.works ? machine.floor : null
  const flies = machine?.flight?.works ? machine.flight : null
  const canDrive = useMemo(() => drives(standOf(assembly, parts)), [assembly, parts])
  const follow = chosen ?? !!flies // or it is soon out of sight
  const putFloor = async (next: Parameters<typeof saveFloor>[0]) => {
    const r = await saveFloor(next, machine!.floor_revision)
    if (r === 'conflict') { await look(); return 'Somebody else, such as your agent, has just changed the floor. Look at it and try again.' }
    return r === 'saved' ? null : r.error
  }
  useEffect(() => { setPlaces({}) }, [machine?.floor]) // a new floor, or the boxes go back where they belong
  const moveBox = useCallback((id: string, x: number, y: number) => {
    const at = (v: number) => Math.min(MOST_FAR / 1000, Math.max(-MOST_FAR / 1000, v))
    setPlaces((old) => ({ ...old, [id]: [at(x), at(y)] }))
    operate(`floor:${id}.x`, at(x) * 1000)
    operate(`floor:${id}.y`, at(y) * 1000)
  }, [operate])
  const width = usePaneSize('machine')
  const on = running !== 'no'
  const works = machine?.motors.some((m) => m.works) ?? false
  const shown = state && on ? state.machine : machine
  const problems = [...new Set([...(state?.problems ?? []), ...(shown?.problems ?? [])])]
  const coded = !!machine?.code && !byHand
  const keyboard = useKeyboard({ project: projectId, controls: shown?.controls ?? noControls, on: running === 'yes', operate })
  const remotes = useMemo(() => sticksOf(shown?.controls ?? noControls), [shown?.controls])
  letGo.current = () => { keyboard.letGo(); for (const [id, value] of atRest(remotes)) operate(id, value) }
  // How far a propeller has turned tells nobody anything.
  const rotors = new Set(machine?.flight?.flight.rotors.map((r) => r.joint_id))
  const joints = (shown?.joints ?? []).filter((j) => !rotors.has(j.joint_id))
  const steered = new Set(remotes.flatMap((s) => [s.roll, s.pitch, s.throttle, s.yaw, s.switchA, s.knob].map((c) => c?.id)))
  return (
    <div className="flex h-full" data-testid="machine" data-running={running}>
      <div className="flex min-h-0 min-w-0 flex-1 flex-col">
        <div className="flex flex-wrap items-center gap-x-4 gap-y-1 border-b border-edge bg-panel px-3 py-1.5 text-sm">
          {modes}
          {machine?.code && !on && <Segmented label="Who sets the pins" value={byHand ? 'hand' : 'code'} onChange={(v) => setByHand(v === 'hand')}
            options={[{ value: 'code', label: `Code of ${machine.code}` }, { value: 'hand', label: 'Pins by hand' }]} />}
          <button className={`btn ${on ? 'btn-on' : 'btn-main'}`} disabled={!on && !works} onClick={() => { if (on) stop(); else { setPlaces({}); start(!byHand) } }}
            title={coded ? 'Runs the code, the circuit and the motors together' : 'Runs the circuit and the motors together'}>
            <Icon name={on ? 'cross' : 'play'} />{on ? 'Stop' : 'Start'}</button>
          {running === 'starting' && <span role="status" className="text-soft">{coded ? 'Compiling the code and starting…' : 'Starting…'}</span>}
          {running === 'yes' && state && <Clock speed={state.code.speed} />}
          {(floor || flies) && running === 'yes' && <button className="btn" onClick={() => operate(floor ? RESTART : FLIGHT_BACK, true)}>Put it back at the start</button>}
          {(floor || flies) && frames && <button className={`btn ${follow ? 'btn-on' : ''}`} aria-pressed={follow} onClick={() => { if (follow) setFitKey(fitKey + 1); setFollow(!follow) }}>Follow it</button>}
          <button className="btn ml-auto" onClick={() => setFitKey(fitKey + 1)}><Icon name="fit" />Fit</button>
        </div>
        {error && <p role="alert" className="border-b border-edge px-3 py-1.5 text-sm text-bad">{error}</p>}
        {note && <p role="status" className="border-b border-edge px-3 py-1.5 text-sm text-soft">{note}</p>}
        <div className="relative min-h-0 flex-1"><Scene assembly={assembly} frames={frames?.motion ?? null} view={shared} fitKey={fitKey} floor={floor} machine={machine} places={places} move={running === 'yes' ? moveBox : null} follow={follow} sees={on ? (state?.pressed ?? none) : none} />
          {!!state?.notes.length && on && <p role="status" className="absolute bottom-3 left-3 max-w-72 rounded bg-warn px-3 py-1.5 text-sm font-semibold text-screen">{state.notes[0]}</p>}
        </div>
        {frames && shown && <Graphs machine={shown} motion={frames.motion} circuit={frames.circuit} version={version} on={on} speed={state?.code.speed ?? 1} />}
      </div>
      <Divider id="machine" label="Width of the panel" axis="x" sizes="after" min={220} rest={320} />
      <aside aria-label="Machine" style={{ width }} className="flex min-h-0 w-[300px] max-w-[70%] shrink-0 flex-col overflow-y-auto border-l border-edge bg-panel text-sm">
        {!!problems.length && (
          <section aria-label="Problems" className="border-b border-edge p-3" aria-live="polite">
            <h3 className="flex items-center gap-1.5 font-semibold text-warn"><Icon name="warn" />{problems.length === 1 ? '1 problem' : `${problems.length} problems`}</h3>
            <ul className="mt-1 grid gap-1.5">{problems.map((p) => <li key={p}>{p}</li>)}</ul>
          </section>
        )}
        {on && shown && (
          <section aria-label="Controls" className="grid gap-4 border-b border-edge p-3">
            {remotes.map((s) => <RemoteControl key={s.ref} s={s} set={(id, v) => operate(id, v)} chips={keyboard.chips} />)}
            {shown.controls.length ? shown.controls.filter((c) => !steered.has(c.id)).map((c) => <ControlRow key={c.id} c={c} set={(v) => operate(c.id, v)} keys={keyboard.chips(c)} />) : <p className="text-soft">This circuit has nothing to operate by hand.</p>}
            {keyboard.any && <p className="text-soft">The keys beside the names work while it runs. Click one to change it.</p>}
          </section>
        )}
        {machine?.flight && <FlyingPanel key={running} out={machine.flight} frames={frames?.motion ?? null} playback={machinePlayback} operate={running === 'yes' ? operate : null} />}
        {machine && !machine.flight && (floor || machine.floor || canDrive) && <Drive floor={floor} frames={frames?.motion ?? null} on={running === 'yes'} places={places}
          edit={floor && (() => setEditing({ given: floor, revision: machine.floor_revision }))} keep={(at) => putFloor(floorWithPlaces(machine.floor!.floor, at))}
          form={(close) => <WheelForm assembly={assembly} parts={parts} floor={machine.floor?.floor ?? null} save={putFloor} cancel={close} />} />}
        {machine && !machine.floor && !machine.flight && works && <ThingsPanel things={machine.things} on={running === 'yes'} operate={operate} save={(t) => saveThings(t, machine.things_revision)}
          beside={Math.ceil((assemblyBounds(assembly, parts).max.x + 0.03) * 100) * 10} />}
        {editing && <FloorPad {...editing} running={on} save={saveFloor} onClose={() => setEditing(null)}
          fresh={async () => { const m = await look(); return m && { floor: m.floor, revision: m.floor_revision } }} />}
        {shown && !!joints.length && <section aria-label="Joints" className="grid gap-3 border-b border-edge p-3">
          <h3 className="font-semibold">Joints</h3>
          {joints.map((j) => <JointRow key={j.joint_id} j={j} frames={frames?.motion ?? null} push={running === 'yes' ? operate : null} />)}
        </section>}
        {shown && <section aria-label="Motors" className="grid gap-2 border-b border-edge p-3">
          <h3 className="font-semibold">Motors</h3>
          {shown.motors.map((m) => (
            <div key={m.actuator_id}>
              <p className="flex justify-between gap-2"><span><b className="font-semibold">{m.ref ?? humanize(m.actuator_id)}</b> <span className="text-soft">drives {humanize(m.joint_id)}</span></span>
                {m.works && frames && <Amps name={m.ref!} frames={frames.circuit} />}</p>
              {!m.works && <p className="mt-0.5 flex gap-1.5 text-warn"><Icon name="warn" className="mt-0.5 shrink-0" />Not simulated: {m.message}</p>}
            </div>
          ))}
          {!shown.motors.length && <p className="text-soft">No motor drives a joint yet. Ask your AI to add one.</p>}
        </section>}
        {on && !!shown?.lights.length && <section aria-label="Lights" className="grid gap-2 border-b border-edge p-3">
          <h3 className="font-semibold">Lights</h3>
          {shown.lights.map((l) => <LightRow key={l.ref} light={l} frames={frames?.circuit ?? null} />)}
        </section>}
        {machine && <Links machine={machine} pressed={on ? (state?.pressed ?? none) : none} link={link} assembly={assembly} parts={parts} />}
        {on && state?.machine.code && <LiveCodePanel state={{ ...state.code, speed: 1 }} send={send} playback={machinePlayback} />}
        {shown && <details className="p-3 text-soft"><summary>What this leaves out</summary><ul className="mt-1 grid gap-1.5">{shown.assumptions.map((a) => <li key={a}>{a}</li>)}</ul></details>}
      </aside>
    </div>
  )
}

function Clock({ speed }: { speed: number }) {
  const time = useRef<HTMLSpanElement>(null)
  useEffect(() => machinePlayback.onReadout((t) => { if (time.current) time.current.textContent = `${t.toFixed(1)} s` }), [])
  return (
    <span className="flex items-center gap-2" data-testid="machine-clock"><span className="busy size-2.5 rounded-full bg-live" /><span ref={time} className="w-14 font-read text-xs" />
      <span className="text-soft" title="Fast signals such as analogWrite take long to calculate">{speed > 0.95 ? 'Real time' : `${Math.max(1, Math.round(speed * 100))} % of real time`}</span></span>
  )
}

/** How fast a machine on wheels is, and how far it has driven. */
function Drive({ floor, frames, on, places, edit, keep, form }: {
  floor: FloorOut | null; frames: RunFrames | null; on: boolean; places: Places; edit: (() => void) | null
  /** Resolves to what went wrong, or null. */
  keep: (places: Places) => Promise<string | null>
  form: (close: () => void) => ReactNode
}) {
  const [open, setOpen] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const moved = Object.keys(places).length
  const speed = useRef<HTMLSpanElement>(null)
  const far = useRef<HTMLSpanElement>(null)
  useEffect(() => {
    const show = (v: number, d: number) => {
      if (speed.current) speed.current.textContent = `${Math.round(v * 100)} cm/s`
      if (far.current) far.current.textContent = d < 1 ? `${Math.round(d * 100)} cm` : `${d.toFixed(2)} m`
    }
    show(0, 0)
    if (!frames) return
    const meter = new Odometer(frames)
    return machinePlayback.onReadout((t) => show(speedAt(frames, t), meter.until(t)))
  }, [frames, floor])
  return (
    <section aria-label="Driving" className="grid gap-1 border-b border-edge p-3">
      <h3 className="font-semibold">Driving</h3>
      {floor ? <>
        <p className="flex justify-between gap-2"><span className="text-soft">Speed</span><span ref={speed} className="font-read text-xs" /></p>
        <p className="flex justify-between gap-2"><span className="text-soft">Driven</span><span ref={far} className="font-read text-xs" data-testid="driven" /></p>
        {!!floor.floor.boxes.length && <p className="text-soft">{on ? 'Drag a box to put it in the way.' : 'While it runs, you can drag the boxes.'}</p>}
      </> : !open && <p className="text-soft">This looks like a machine with wheels. On a floor, it can drive.</p>}
      {!open && <div className="mt-1 flex flex-wrap gap-1.5">
        {edit && <button className="btn" onClick={edit}>Edit the floor…</button>}
        {!!moved && floor && <button className="btn" title={on ? 'This stops the machine' : undefined} onClick={() => void keep(places).then(setError)}>{moved === 1 ? 'Keep the box here' : 'Keep the boxes here'}</button>}
        <button className="btn" onClick={() => { setError(null); setOpen(true) }}>{floor ? 'Wheels…' : 'Put it on a floor…'}</button>
      </div>}
      {open && form(() => setOpen(false))}
      {error && <p role="alert" className="text-bad">{error}</p>}
    </section>
  )
}

function Scene({ assembly, frames, view, fitKey, floor, machine, places, move, follow, sees }: {
  assembly: Assembly; frames: RunFrames | null; view: SharedView; fitKey: number; floor: FloorOut | null; machine: Machine | null
  places: Places; move: ((id: string, x: number, y: number) => void) | null; follow: boolean; sees: Record<string, boolean | number>
}) {
  const parts = useStudio((s) => s.live.parts)
  const versions = useStudio((s) => s.live.partVersion)
  const groups = useRef(new Map<string, Group>())
  const kin = useMemo(() => new Kinematics(assembly), [assembly])
  const things = (!machine?.floor && !machine?.flight && machine?.things) || noThings
  const flies = !!machine?.flight?.works
  const table = machine ? toBase(machine.table) : 0
  const bounds = useMemo(() => {
    const still = assemblyBounds(assembly, parts)
    if (floor) return floorBounds(floor.floor, toBase(floor.level), still)
    return things.length ? withThings(still, things, table) : still
  }, [assembly, parts, floor, things, table])
  const poses = useCallback(() => {
    if (frames?.count) return placed(kin, assembly, frames, machinePlayback.t)
    if (!floor) return kin.home
    const at = atStart(floor.floor)
    return new Map([...kin.home].map(([id, m]) => [id, at.clone().multiply(m)]))
  }, [kin, assembly, frames, floor])
  const place = useCallback((id: string) => poses().get(id) ?? kin.home.get(id)!, [poses, kin])
  return (
    <Stage3D bounds={bounds} view={view} fitKey={fitKey} snug={!!floor} label="The machine, live">
      <Instances instances={assembly.instances} parts={parts} versions={versions} groups={groups} tones={noTones} clip={null} fresh={none} place={place} />
      {frames && <Driver kin={kin} assembly={assembly} frames={frames} groups={groups} playback={machinePlayback} />}
      {!!things.length && <ThingsScene things={things} table={table} frames={frames} playback={machinePlayback} />}
      {floor && <FloorScene out={floor} places={places} move={move} />}
      {floor && frames && <Track frames={frames} playback={machinePlayback} level={toBase(floor.level)} />}
      {flies && <FlightScene frames={frames} playback={machinePlayback} level={table} />}
      {flies && frames && <Track frames={frames} playback={machinePlayback} level={table} />}
      {(floor || flies) && frames && follow && <FollowCamera frames={frames} playback={machinePlayback} out={floor} level={floor ? toBase(floor.level) : table} near={floor ? 0.75 : 1.9} />}
      {floor && machine?.links.map((l) => l.kind === 'sight' && typeof sees[l.ref] === 'number'
        && <Sight key={l.ref} link={l} far={(sees[l.ref] as number) / 100} pose={() => poses().get(l.instance_id)} playback={machinePlayback} />)}
    </Stage3D>
  )
}

/** The position of a joint, between its end stops if it has any. The user can push one that has no motor. */
function JointRow({ j, frames, push }: { j: MachineJoint; frames: RunFrames | null; push: ((control: string, value: number) => void) | null }) {
  const text = useRef<HTMLSpanElement>(null)
  const dot = useRef<HTMLSpanElement>(null)
  const hand = useRef<HTMLInputElement>(null)
  const held = useRef(0)
  const byHand = push && j.by_hand
  const low = j.lower && toBase(j.lower)
  const high = j.upper && toBase(j.upper)
  const show = useCallback((x: number) => {
    if (text.current) text.current.textContent = j.turns ? `${sig((x * 180) / Math.PI, 4)}°` : `${sig(x * 1000, 4)} mm`
    if (dot.current && low !== null && high !== null) dot.current.style.left = `${Math.min(100, Math.max(0, ((x - low) / (high - low || 1)) * 100))}%`
    // Shortly after the user has moved it, the slider shows where they want to go. Then it shows the joint again.
    if (hand.current && performance.now() - held.current > 700) hand.current.value = String(j.turns ? (x * 180) / Math.PI : x * 1000)
  }, [j, low, high])
  useEffect(() => {
    if (!frames) { show(toBase(j.start)); return }
    return machinePlayback.onReadout((t) => show(frames.value(`q(${j.joint_id})`, t)))
  }, [frames, j, show])
  return (
    <div data-testid={`joint-${j.joint_id}`}>
      <p className="flex justify-between gap-2"><span>{humanize(j.joint_id)}</span><span ref={text} className="font-read text-xs" /></p>
      {byHand && <input ref={hand} type="range" aria-label={`Push ${humanize(j.joint_id)} by hand`} title="It has no motor, so you can push it" className="mt-1 w-full accent-beam"
        min={j.lower!.value} max={j.upper!.value} step={(j.upper!.value - j.lower!.value) / 200} defaultValue={j.start.value}
        onChange={(e) => { held.current = performance.now(); push(byHand, Number(e.target.value)) }} />}
      {!byHand && low !== null && high !== null && <div className="relative mx-1.5 mt-1.5 h-1 rounded bg-screen" title={`From ${j.lower!.value} to ${j.upper!.value} ${j.upper!.unit}`}>
        <span ref={dot} className="absolute -top-1 size-3 -translate-x-1/2 rounded-full bg-beam" /></div>}
    </div>
  )
}

const currentOf = (name: string, frames: RunFrames) => [`I(${name}.VCC)`, `I(${name}.A+)`, `I(${name})`].find((c) => frames.index.has(c)) ?? `I(${name})`

function Amps({ name, frames }: { name: string; frames: RunFrames }) {
  const text = useRef<HTMLSpanElement>(null)
  useEffect(() => machinePlayback.onReadout((t) => { if (text.current) text.current.textContent = si(frames.value(currentOf(name, frames), t), 'A') }), [name, frames])
  return <span ref={text} className="font-read text-xs" />
}

const GLOW: Record<string, string> = { red: '#ff4b42', green: '#3ee070', yellow: '#ffd23e', blue: '#4f8dff', white: '#f4f8ff' }

/** An LED, as bright as its current makes it. */
function LightRow({ light, frames }: { light: Machine['lights'][number]; frames: RunFrames | null }) {
  const color = GLOW[light.color] ?? light.color
  const dot = useRef<HTMLSpanElement>(null)
  const word = useRef<HTMLSpanElement>(null)
  useEffect(() => {
    if (!frames) return
    return machinePlayback.onReadout((t) => {
      const share = Math.min(1, Math.max(0, frames.value(`I(${light.ref})`, t) / light.bright))
      if (dot.current) { dot.current.style.opacity = String(0.12 + 0.88 * share ** 0.5); dot.current.style.boxShadow = share > 0.02 ? `0 0 10px ${color}` : 'none' }
      if (word.current) word.current.textContent = share > 0.02 ? 'On' : 'Off'
    })
  }, [light, color, frames])
  return (
    <p className="flex items-center gap-2" data-testid={`light-${light.ref}`}><span ref={dot} className="size-3.5 shrink-0 rounded-full" style={{ background: color, opacity: 0.12 }} />
      <span className="flex-1"><b className="font-semibold">{light.ref}</b> <span className="text-soft">{light.name}</span></span><span ref={word} className="font-read text-xs">Off</span></p>
  )
}

function Graphs({ machine, motion, circuit, version, on, speed }: { machine: Machine; motion: RunFrames; circuit: RunFrames; version: number; on: boolean; speed: number }) {
  const moved = machine.motors.filter((m) => m.works)
  // The joint with end stops says more than the shaft that drives it.
  const joint = machine.joints.find((j) => j.lower && j.upper) ?? machine.joints.find((j) => moved.some((m) => m.joint_id === j.joint_id)) ?? machine.joints[0]!
  const currents = moved.map((m, slot) => ({ channel: currentOf(m.ref!, circuit), slot }))
  const shared = { version, playback: machinePlayback, follow: on ? Math.max(1, speed * 8) : undefined }
  const wheels = machine.floor?.works ? machine.floor.wheels.filter((w) => motion.index.has(`qd(${w.joint_id})`)) : []
  return (
    <GraphStack id="machine-graphs">
      {machine.flight?.works ? <Scope title="Height" unit="cm" scale={100} run={motion} traces={[{ channel: 'flight(z)', slot: 3 }]} {...shared} />
        : wheels.length ? <Scope title="Speed of the wheels" unit="rpm" scale={30 / Math.PI} run={motion} traces={wheels.map((w, slot) => ({ channel: `qd(${w.joint_id})`, slot }))} {...shared} />
        : <Scope title={humanize(joint.joint_id)} unit={joint.turns ? '°' : 'mm'} scale={joint.turns ? 180 / Math.PI : 1000} run={motion} traces={[{ channel: `q(${joint.joint_id})`, slot: 3 }]} {...shared} />}
      <Scope title="Current" unit="A" run={circuit} traces={currents} {...shared} />
    </GraphStack>
  )
}

/** Which joint presses which switch, with a form to add one. */
function Links({ machine, pressed, link, assembly, parts }: { assembly: Assembly; parts: Record<string, Part>; machine: Machine; pressed: Record<string, boolean | number>; link: (args: { links?: Link[]; remove?: string[] }) => Promise<string | null> }) {
  const [adding, setAdding] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const free = machine.linkable.filter((l) => l.kind !== 'servo' && (l.kind !== 'line' || machine.floor?.works) && (l.kind !== 'motion' || machine.flight?.works) && !machine.links.some((x) => x.ref === l.ref))
  const run = async (args: { links?: Link[]; remove?: string[] }) => {
    const problem = await link(args)
    setError(problem)
    if (!problem && args.links) setAdding(false)
  }
  const links = machine.links.filter((l) => l.kind !== 'servo') // how a servo is mounted presses nothing
  if (!links.length && !free.length) return null
  return (
    <section aria-label="Pressed by the machine" className="border-b border-edge p-3">
      <h3 className="font-semibold">{links.some((l) => l.kind === 'sight' || l.kind === 'line' || l.kind === 'motion') ? 'Switches and sensors' : 'Pressed by the machine'}</h3>
      <ul className="mt-1 grid gap-1.5">
        {links.map((l) => {
          // Over the edge of a line, a sensor sees some of it.
          const now = l.kind === 'line' ? Number(pressed[l.ref] ?? 0) > 50 : pressed[l.ref]
          return (
            <li key={l.ref} className="flex items-start gap-2" data-testid={`link-${l.ref}`} data-pressed={now === true}>
              <span className={`mt-1 size-2.5 shrink-0 rounded-full border border-edge2 ${now === true ? 'bg-live' : ''}`} />
              <span className="min-w-0 flex-1"><b className="font-semibold">{l.ref}</b> <span className="text-soft">{linkText(l)}</span></span>
              <button className="btn px-1.5 py-0.5" aria-label={`Remove the link of ${l.ref}`} onClick={() => void run({ remove: [l.ref] })}><Icon name="cross" size={12} /></button>
            </li>
          )
        })}
      </ul>
      {!links.length && <p className="mt-1 text-soft">No joint presses a switch or turns a sensor yet.</p>}
      {adding ? <LinkForm assembly={assembly} parts={parts} machine={machine} free={free} save={(l) => void run({ links: [l] })} cancel={() => setAdding(false)} />
        : !!free.length && <button className="btn mt-2" onClick={() => setAdding(true)}>Link a switch or sensor</button>}
      {error && <p role="alert" className="mt-1.5 text-bad">{error}</p>}
    </section>
  )
}

function LinkForm({ machine, free, save, cancel, assembly, parts }: { assembly: Assembly; parts: Record<string, Part>; machine: Machine; free: Machine['linkable']; save: (l: Link) => void; cancel: () => void }) {
  const [ref, setRef] = useState(free[0]?.ref ?? '')
  const part = free.find((l) => l.ref === ref)
  const joints = machine.joints.filter((j) => (part?.kind !== 'angle' || j.turns) && (part?.kind !== 'distance' || !j.turns))
  const [joint, setJoint] = useState(machine.joints[0]?.joint_id ?? '')
  const j = joints.find((x) => x.joint_id === joint) ?? joints[0]
  const [side, setSide] = useState<'above' | 'below'>('above')
  const [at, setAt] = useState('')
  const [full, setFull] = useState('')
  const flies = !!machine.flight?.works
  const drivesNow = !!machine.floor?.works || flies
  const [ahead, setAhead] = useState(drivesNow)
  const [way, setWay] = useState<'front' | 'back' | 'left' | 'right' | 'down'>(flies ? 'down' : 'front')
  const [carrier, setCarrier] = useState('')
  // On a machine that drives, a sensor sits on a part and looks at the floor or over it.
  const rides = part?.kind === 'line' || part?.kind === 'motion' || (part?.kind === 'distance' && drivesNow && ahead)
  const taken = new Set(machine.links.flatMap((l) => ('instance_id' in l ? [l.instance_id] : [])))
  const own = assembly.instances.filter((i) => parts[i.part_id]?.component_id === part?.component_id)
  const on = assembly.instances.find((i) => i.id === carrier) ?? own.find((i) => !taken.has(i.id)) ?? own[0] ?? assembly.instances[0]
  const mounted = (): Link | null => {
    const shape = on && parts[on.part_id]
    if (!on || !shape) return null
    const [x, y] = forwards(assembly, machine.floor?.wheels.map((w) => w.joint_id) ?? [])
    const [dx, dy] = { front: [x, y], back: [-x, -y], left: [-y, x], right: [y, -x], down: [0, 0] }[way] as [number, number]
    if (part?.kind === 'motion') {
      const up = mountOf(shape, on.transform, [0, 0, 1])
      const ahead = mountOf(shape, on.transform, [1, 0, 0])
      return up && ahead && { kind: 'motion', ref, instance_id: on.id, point: up.point, x_axis: ahead.direction, z_axis: up.direction }
    }
    const m = mountOf(shape, on.transform, part?.kind === 'line' || way === 'down' ? [0, 0, -1] : [dx, dy, 0])
    return m && (part?.kind === 'line' ? { kind: 'line', ref, instance_id: on.id, point: m.point } : { kind: 'sight', ref, instance_id: on.id, ...m })
  }
  const unit = j?.turns ? 'deg' : 'mm'
  const number = (text: string) => (text.trim() && Number.isFinite(Number(text.replace(',', '.'))) ? Number(text.replace(',', '.')) : null)
  const a = number(at)
  const b = number(full)
  const made: Link | null = rides ? mounted() : !part || !j ? null
    : part.kind === 'angle' ? { kind: 'angle', ref, joint_id: j.joint_id, at_home: { value: a ?? 0, unit: 'deg' }, turns: 1 }
    : a === null ? null
    : part.kind === 'switch' ? { kind: 'switch', ref, joint_id: j.joint_id, pressed: side, at: { value: a, unit } }
    : part.kind === 'distance' ? { kind: 'distance', ref, joint_id: j.joint_id, at_zero: { value: a, unit: 'mm' }, grows: side }
    : b === null ? null : { kind: 'knob', ref, joint_id: j.joint_id, at_zero: { value: a, unit }, at_full: { value: b, unit } }
  const field = (label: string, value: string, set: (v: string) => void) => (
    <label className="flex items-center justify-between gap-2"><span className="text-soft">{label}</span>
      <span className="flex items-center gap-1.5"><input className="field w-20 py-1" inputMode="decimal" value={value} onChange={(e) => set(e.target.value)} />{part?.kind === 'angle' || j?.turns ? '°' : 'mm'}</span></label>
  )
  return (
    <form aria-label="New link" className="mt-2 grid gap-2 rounded border border-edge2 p-2" onSubmit={(e) => { e.preventDefault(); if (made) save(made) }}>
      <label className="flex items-center justify-between gap-2"><span className="text-soft">Part</span>
        <select className="field w-40 py-1" value={ref} onChange={(e) => setRef(e.target.value)}>{free.map((l) => <option key={l.ref} value={l.ref}>{l.ref}, {l.name}</option>)}</select></label>
      {part?.kind === 'distance' && drivesNow && <Segmented label="What it measures" value={ahead ? 'way' : 'joint'} onChange={(v) => setAhead(v === 'way')} options={[{ value: 'way', label: 'What is ahead' }, { value: 'joint', label: 'A joint' }]} />}
      {rides && <label className="flex items-center justify-between gap-2"><span className="text-soft">Sits on</span>
        <select className="field w-40 py-1" value={on?.id ?? ''} onChange={(e) => setCarrier(e.target.value)}>{assembly.instances.map((i) => <option key={i.id} value={i.id}>{humanize(i.id)}</option>)}</select></label>}
      {rides && part?.kind === 'distance' && <label className="flex items-center justify-between gap-2"><span className="text-soft">Looks to the</span>
        <select className="field w-40 py-1" value={way} onChange={(e) => setWay(e.target.value as typeof way)}><option value="front">Front</option><option value="back">Back</option><option value="left">Left</option><option value="right">Right</option>{flies && <option value="down">Floor</option>}</select></label>}
      {!rides && <label className="flex items-center justify-between gap-2"><span className="text-soft">Joint</span>
        <select className="field w-40 py-1" value={j?.joint_id ?? ''} onChange={(e) => setJoint(e.target.value)}>{joints.map((x) => <option key={x.joint_id} value={x.joint_id}>{humanize(x.joint_id)}</option>)}</select></label>}
      {part?.kind === 'switch' && <>
        <Segmented label="Pressed" value={side} onChange={setSide} options={[{ value: 'above', label: 'Pressed above' }, { value: 'below', label: 'Pressed below' }]} />
        {field('Position', at, setAt)}
      </>}
      {part?.kind === 'distance' && !rides && <>
        {field('Touches at', at, setAt)}
        <Segmented label="The distance grows" value={side} onChange={setSide} options={[{ value: 'above', label: 'Grows above' }, { value: 'below', label: 'Grows below' }]} />
      </>}
      {part?.kind === 'knob' && <>{field('At 0', at, setAt)}{field('At full', full, setFull)}</>}
      {part?.kind === 'angle' && field('Measures at 0', at, setAt)}
      <div className="flex gap-1.5"><button className="btn btn-main" disabled={!made}>Save</button><button type="button" className="btn" onClick={cancel}>Cancel</button></div>
    </form>
  )
}
