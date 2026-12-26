import { useThree } from '@react-three/fiber'
import { useCallback, useEffect, useMemo, useRef, useState, useSyncExternalStore, type ReactNode } from 'react'
import { ConeGeometry, CylinderGeometry, Group, Mesh, MeshBasicMaterial, Quaternion, Vector3 } from 'three'
import { Instances, makeSharedView, Stage3D, type SharedView, type Tone } from '@/components/Scene3D'
import { GraphStack } from '@/components/Panes'
import { Scope, useZoom } from '@/components/Scope'
import { Transport } from '@/components/Transport'
import { Empty, Icon, Segmented, VerdictMark, verdictText } from '@/components/ui'
import { frameStore, type RunFrames } from '@/lib/frames'
import { FloorScene, Track } from '@/components/FloorScene'
import { FlightScene } from '@/components/Flying'
import { ThingsScene } from '@/components/Things'
import { floorBounds, moves, pathBounds, placed, placesAt, type RecordedFloor } from '@/lib/floor'
import { assemblyBounds, Kinematics, metres, toScene } from '@/lib/kinematics'
import { humanize } from '@/lib/labels'
import { shownFrom } from '@/lib/markers'
import { withThings } from '@/lib/things'
import { si, toBase } from '@/lib/units'
import { motionPlayback, type Playback } from '@/state/playback'
import type { RunView } from '@/state/reducer'
import { useStudio } from '@/state/studio'
import { useUi } from '@/state/ui'
import type { Actuator, Assembly, Load } from '@/types/forge'
import { RunPicker } from './CircuitSimView'
import { MachineView } from './MachineView'

const none = {}

/** Switches the motion tab between recorded runs and the machine that runs live. */
function MotionModes() {
  const live = useUi((s) => s.motionLive)
  return (
    <Segmented label="Show" value={live ? 'live' : 'runs'} onChange={(v) => useUi.getState().set({ motionLive: v === 'live' })}
      options={[{ value: 'runs', label: 'Recordings' }, { value: 'live', label: 'Live' }]} />
  )
}

export default function MotionView() {
  const live = useUi((s) => s.motionLive)
  const replaying = useStudio((s) => s.replay !== null)
  // Without any recording, a machine that can move is the better thing to show.
  const machine = useStudio((s) => !!s.live.assembly?.actuators.length && !Object.values(s.live.runs).some((r) => r.run.kind === 'mujoco' || r.run.kind === 'cosim'))
  useEffect(() => { if (live === null && machine && !replaying) useUi.getState().set({ motionLive: true }) }, [live, machine, replaying])
  return live && !replaying ? <MachineView modes={<MotionModes />} /> : <Recordings modes={replaying ? null : <MotionModes />} />
}

function Recordings({ modes }: { modes: ReactNode }) {
  const runs = useStudio((s) => s.view.runs)
  const order = useStudio((s) => s.view.runOrder)
  const wanted = useUi((s) => s.motionRun)
  const compare = useUi((s) => s.compareRun)
  const version = useSyncExternalStore(frameStore.subscribe, frameStore.getVersion)
  const list = useMemo(() => order.map((id) => runs[id]!).filter((r) => r.run.kind === 'mujoco' || r.run.kind === 'cosim'), [order, runs])
  const a = list.find((r) => r.run.id === wanted) ?? list.at(-1)
  const b = compare ? list.find((r) => r.run.id === compare && r !== a) : undefined
  const fa = frameStore.get(a?.run.id)
  const fb = frameStore.get(b?.run.id)
  const [shared] = useState<SharedView>(makeSharedView)
  const [fitKey, setFitKey] = useState(0)
  const [motor, setMotor] = useState<string | null>(null)
  // The longer run sets the clock; the shorter one holds its last frame.
  const clock = fb && fa && fb.duration > fa.duration ? fb : fa
  useEffect(() => { motionPlayback.setRun(clock) }, [clock])
  useEffect(() => { motionPlayback.kick() }, [version])
  if (!a) return (
    <div className="flex h-full flex-col">{modes && <div className="border-b border-edge bg-panel px-3 py-1.5">{modes}</div>}
      <div className="min-h-0 flex-1"><Empty title="No motion simulation yet">When the agent tests the mechanism, it moves here, with the load on each motor.</Empty></div></div>
  )
  const others = list.filter((r) => r !== a)
  return (
    <div className="flex h-full flex-col">
      <div className="flex flex-wrap items-center gap-x-5 gap-y-1 border-b border-edge bg-panel px-3 py-1.5">
        {modes}
        <RunPicker label="Run" runs={list} value={a.run.id} onChange={(id) => useUi.getState().set({ motionRun: id, compareRun: null })} />
        {b ? (
          <>
            <RunPicker label="Compared with" runs={others} value={b.run.id} onChange={(id) => useUi.getState().set({ compareRun: id })} />
            <button className="btn" onClick={() => useUi.getState().set({ compareRun: null })}>Stop comparing</button>
          </>
        ) : others.length > 0 && <button className="btn" onClick={() => useUi.getState().set({ compareRun: others.at(-1)!.run.id })}>Compare runs</button>}
        {a.run.status === 'running' && <span className="text-sm text-soft">{a.message} {Math.round(a.progress * 100)}%</span>}
        <button className="btn ml-auto" onClick={() => setFitKey(fitKey + 1)}><Icon name="fit" />Fit</button>
      </div>
      <div className={`grid min-h-0 flex-1 ${b ? 'grid-cols-2 divide-x divide-edge2' : ''}`}>
        {(b ? [b, a] : [a]).map((r) => (
          <Pane key={r.run.id} r={r} frames={frameStore.get(r.run.id)} version={version} view={shared} fitKey={fitKey} titled={!!b} motor={motor} onMotor={setMotor} />
        ))}
      </div>
      <Transport playback={motionPlayback} markers={[...(b?.run.markers ?? []), ...a.run.markers]} jumpTo={(m) => shownFrom(m, b?.run.markers.includes(m) ? fb : fa)} />
    </div>
  )
}

function Pane({ r, frames, version, view, fitKey, titled, motor, onMotor }: {
  r: RunView; frames: RunFrames | undefined; version: number; view: SharedView; fitKey: number; titled: boolean
  motor: string | null; onMotor: (id: string) => void
}) {
  const { assembly, run } = r
  if (!assembly || !frames) {
    return <Empty title={run.status === 'running' ? 'Waiting for the first frames' : 'This run has no recording'}>{run.error ?? 'Its checks are listed in the inspector.'}</Empty>
  }
  const active = assembly.actuators.find((a) => a.id === motor)
    ?? assembly.actuators.find((a) => run.markers.some((m) => m.ref === a.id || m.ref === a.joint_id)) ?? assembly.actuators.at(-1)
  const gauges = assembly.actuators.map((a) => <TorqueGauge key={a.id} a={a} frames={frames} version={version} active={a.id === active?.id} onPick={() => onMotor(a.id)} />)
  return (
    <section aria-label={run.title} data-testid="motion-pane" className="flex min-h-0 min-w-0 flex-col">
      <div className="relative min-h-0 flex-1">
        <MotionScene assembly={assembly} r={r} frames={frames} view={view} fitKey={fitKey} />
        {titled && <p className="absolute top-3 left-3 flex items-center gap-2 rounded bg-panel px-2.5 py-1 text-sm font-semibold"><VerdictMark run={run} />{run.title}<span className="font-normal text-soft">{verdictText(run)}</span></p>}
        {!titled && <div className="absolute right-3 bottom-3 max-h-[80%] w-64 space-y-2 overflow-y-auto">{gauges}</div>}
        <Marker r={r} frames={frames} version={version} />
      </div>
      {/* Two scenes side by side are too narrow to put the gauges over them. */}
      {titled && <div className="grid max-h-44 shrink-0 grid-cols-[repeat(auto-fit,minmax(190px,1fr))] gap-2 overflow-y-auto border-t border-edge p-2">{gauges}</div>}
      {active && <MotionScope a={active} assembly={assembly} frames={frames} version={version} />}
    </section>
  )
}

function MotionScope({ a, assembly, frames, version }: { a: Actuator; assembly: Assembly; frames: RunFrames; version: number }) {
  const linear = assembly.joints.find((j) => j.id === a.joint_id)?.kind === 'prismatic'
  const torque = ['tau_req', 'tau_avail', 'tau'].map((k, slot) => ({ channel: `${k}(${a.id})`, slot })).filter((t) => frames.index.has(t.channel))
  const [zoom, onZoom] = useZoom(frames)
  const position = [{ channel: `q(${a.joint_id})`, slot: 3 }].filter((t) => frames.index.has(t.channel))
  return (
    <GraphStack id="motion">
      <Scope title={linear ? 'Force' : 'Torque'} unit={linear ? 'N' : 'N·m'} run={frames} version={version} traces={torque} playback={motionPlayback} zoom={zoom} onZoom={onZoom} />
      {frames.index.has('flight(z)') ? <Scope title="Height" unit="cm" scale={100} run={frames} version={version} traces={[{ channel: 'flight(z)', slot: 3 }]} playback={motionPlayback} zoom={zoom} onZoom={onZoom} />
        : <Scope title={linear ? 'Position' : 'Angle'} unit={linear ? 'm' : '°'} scale={linear ? 1 : 180 / Math.PI} run={frames} version={version} traces={position} playback={motionPlayback} zoom={zoom} onZoom={onZoom} />}
    </GraphStack>
  )
}

/** Needed torque as a bar against the motor's limit at its current speed. Red when the motor can't deliver it. */
export function TorqueGauge({ a, frames, version, active, onPick }: { a: Actuator; frames: RunFrames; version: number; active: boolean; onPick: () => void }) {
  const need = frames.index.has(`tau_req(${a.id})`) ? `tau_req(${a.id})` : `tau(${a.id})`
  const planned = need.startsWith('tau_req')
  const unit = a.kind === 'linear' ? 'N' : 'N·m'
  const full = useMemo(() => {
    const max = (ch: string) => frames.column(ch).reduce((m, v) => (Number.isFinite(v) ? Math.max(m, Math.abs(v)) : m), 0)
    return Math.max(max(need), max(`tau_avail(${a.id})`), 1e-9) * 1.1
  }, [frames, need, a.id, version]) // eslint-disable-line
  const root = useRef<HTMLButtonElement>(null)
  const bar = useRef<HTMLDivElement>(null)
  const tick = useRef<HTMLDivElement>(null)
  const text = useRef<HTMLSpanElement>(null)
  const state = useRef<HTMLSpanElement>(null)
  useEffect(() => {
    const off = motionPlayback.onReadout((t) => {
      if (!root.current) return // leaving the tab: the meter is gone just before this listener is
      const v = Math.abs(frames.value(need, t))
      const lim = frames.value(`tau_avail(${a.id})`, t)
      const over = Number.isFinite(lim) && v > lim
      root.current!.dataset.over = String(over)
      bar.current!.style.transform = `scaleX(${Math.min(1, v / full) || 0})`
      bar.current!.style.background = over ? '#ff6b5e' : '#a9c3cd'
      tick.current!.style.display = Number.isFinite(lim) ? '' : 'none'
      tick.current!.style.left = `${Math.min(100, (lim / full) * 100)}%`
      text.current!.textContent = Number.isFinite(lim) ? `${si(v, unit)} of ${si(lim, unit)}` : `${si(v, unit)}, limit unknown`
      state.current!.textContent = over ? 'Over its limit' : ''
    })
    return () => off()
  }, [frames, need, a.id, full, unit])
  return (
    <button ref={root} data-testid={`gauge-${a.id}`} onClick={onPick} aria-pressed={active}
      className={`block w-full rounded border bg-panel px-2.5 py-2 text-left ${active ? 'border-ink' : 'border-edge2'}`}>
      <span className="flex justify-between text-sm"><span className="font-semibold">{humanize(a.id)}</span><span ref={state} className="font-semibold text-bad" /></span>
      <span className="relative mt-1.5 block h-2.5 bg-screen">
        <span ref={bar} className="absolute inset-0 origin-left" />
        <span ref={tick} className="absolute -inset-y-1 w-0.5 bg-ink" />
      </span>
      <span className="mt-1.5 flex justify-between gap-1 text-xs whitespace-nowrap"><span className="text-soft">{planned ? 'Needed' : 'Applied'}</span><span ref={text} className="font-read" /></span>
    </button>
  )
}

function Marker({ r, frames, version }: { r: RunView; frames: RunFrames; version: number }) {
  const el = useRef<HTMLParagraphElement>(null)
  const { markers } = r.run
  const shown = useMemo(() => markers.map((m) => ({ m, from: shownFrom(m, frames) })), [markers, frames, version]) // eslint-disable-line
  useEffect(() => motionPlayback.onTick((t) => {
    const hit = shown.findLast((x) => t >= x.from)?.m
    if (!el.current) return
    el.current.hidden = !hit
    el.current.textContent = hit?.message ?? ''
  }), [shown])
  return <p ref={el} hidden data-testid="stall-note" className="absolute bottom-3 left-3 max-w-60 rounded bg-bad px-3 py-1.5 text-sm font-semibold text-screen" />
}

function MotionScene({ assembly, r, frames, view, fitKey }: { assembly: Assembly; r: RunView; frames: RunFrames; view: SharedView; fitKey: number }) {
  const parts = useStudio((s) => s.view.parts)
  const versions = useStudio((s) => s.view.partVersion)
  const groups = useRef(new Map<string, Group>())
  const kin = useMemo(() => new Kinematics(assembly), [assembly])
  const still = useMemo(() => assemblyBounds(assembly, parts), [assembly, parts])
  const { count } = frames
  const { floor, things } = r
  const table = still.isEmpty() ? 0 : still.min.y
  const bounds = useMemo(() => {
    const path = pathBounds(frames, still)
    return floor ? path.clone().union(floorBounds(floor.floor, toBase(floor.level), still)) : withThings(path, things, table)
  }, [frames, still, count, floor, things, table]) // eslint-disable-line
  const place = useCallback((id: string) => placed(kin, assembly, frames, motionPlayback.t).get(id) ?? kin.home.get(id)!, [kin, assembly, frames])
  const tones = useMemo(() => {
    const m = new Map<string, Tone>()
    for (const k of r.run.markers) {
      const joint = assembly.actuators.find((a) => a.id === k.ref)?.joint_id ?? k.ref
      const id = assembly.instances.find((i) => i.id === k.ref)?.id ?? assembly.joints.find((j) => j.id === joint)?.child
      if (id) m.set(id, k.kind === 'collision' ? 'clash' : 'stall')
    }
    return m
  }, [r.run.markers, assembly])
  return (
    <Stage3D bounds={bounds} view={view} fitKey={fitKey} snug={!!floor} label={`Motion replay, ${r.run.title}`}>
      <Instances instances={assembly.instances} parts={parts} versions={versions} groups={groups} tones={tones} clip={null} fresh={none} place={place} />
      <Driver kin={kin} assembly={assembly} frames={frames} groups={groups} />
      {!!things.length && <ThingsScene things={things} table={table} frames={frames} playback={motionPlayback} />}
      {floor && <RecordedScene floor={floor} />}
      {frames.index.has('flight(x)') && <FlightScene frames={frames} playback={motionPlayback} level={table} />}
      {moves(frames) && <Track frames={frames} playback={motionPlayback} level={still.isEmpty() ? 0 : still.min.y} />}
    </Stage3D>
  )
}

/** The floor of a recording, with its boxes where they stood at the time that is shown. */
function RecordedScene({ floor }: { floor: RecordedFloor }) {
  const [places, setPlaces] = useState(() => placesAt(floor, motionPlayback.t))
  useEffect(() => {
    if (!floor.moves?.length) { setPlaces({}); return }
    return motionPlayback.onTick((t) => { const now = placesAt(floor, t); setPlaces((old) => (JSON.stringify(old) === JSON.stringify(now) ? old : now)) })
  }, [floor])
  return <FloorScene out={floor} places={places} move={null} />
}

const G = 9.81
function loadForce(l: Load): { dir: Vector3; newtons: number } | null {
  const scale: Record<string, number> = { N: 1, mN: 1e-3, kN: 1e3, kg: G, g: G / 1000 }
  const k = scale[l.magnitude.unit]
  if (l.kind === 'torque' || !k) return null
  return { newtons: l.magnitude.value * k, dir: l.kind === 'payload' ? new Vector3(0, -1, 0) : toScene(l.direction!) }
}

/** Drawn over the parts, because a load usually acts at a point inside one. */
function makeArrow(dir: Vector3, len: number): Group {
  const material = new MeshBasicMaterial({ color: '#ff9a4d', depthTest: false })
  const shaft = new Mesh(new CylinderGeometry(len * 0.022, len * 0.022, len * 0.78, 12).translate(0, len * 0.39, 0), material)
  const head = new Mesh(new ConeGeometry(len * 0.075, len * 0.24, 20).translate(0, len * 0.88, 0), material)
  const arrow = new Group().add(shaft, head)
  arrow.children.forEach((m) => { m.renderOrder = 10 })
  arrow.quaternion.copy(new Quaternion().setFromUnitVectors(new Vector3(0, 1, 0), dir.clone().normalize()))
  return arrow
}

/** Moves the parts and force arrows on every playback tick, without rendering React. */
export function Driver({ kin, assembly, frames, groups, playback = motionPlayback }: { playback?: Playback; kin: Kinematics; assembly: Assembly; frames: RunFrames; groups: React.RefObject<Map<string, Group>> }) {
  const invalidate = useThree((s) => s.invalidate)
  const arrows = useMemo(() => {
    const loads = assembly.loads.flatMap((l) => { const f = loadForce(l); return f && f.newtons > 0 ? [{ l, ...f }] : [] })
    const max = Math.max(...loads.map((x) => x.newtons), 1e-9)
    return loads.map((x) => {
      const len = 0.03 + 0.05 * (x.newtons / max)
      const arrow = makeArrow(x.dir, len)
      return { arrow, id: x.l.instance_id, point: x.l.point ? metres(x.l.point) : new Vector3() }
    })
  }, [assembly])
  useEffect(() => () => arrows.forEach((a) => a.arrow.children.forEach((m) => { if (m instanceof Mesh) { m.geometry.dispose(); (m.material as MeshBasicMaterial).dispose() } })), [arrows])
  useEffect(() => playback.onTick((t) => {
    const pose = placed(kin, assembly, frames, Math.min(t, frames.duration))
    for (const [id, g] of groups.current) { const m = pose.get(id); if (m) { g.matrix.copy(m); g.matrixWorldNeedsUpdate = true } }
    for (const a of arrows) { const m = pose.get(a.id); if (m) a.arrow.position.copy(a.point).applyMatrix4(m) }
    invalidate()
  }), [kin, assembly, frames, groups, arrows, invalidate, playback])
  return arrows.map((a, i) => <primitive key={i} object={a.arrow} />)
}
