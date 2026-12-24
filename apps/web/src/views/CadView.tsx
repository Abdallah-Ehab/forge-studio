import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { Box3, Matrix4, Plane, Vector3, type Group } from 'three'
import { Assembling, AxisLine, Dimensions, Instances, picture, Ruler, SceneLabel, Stage3D, type Tone } from '@/components/Scene3D'
import { Empty, Icon, Segmented } from '@/components/ui'
import { AddShape, GoOnByHand, StartByHand, useByHand } from '@/components/ByHand'
import { ShareButton } from '@/components/ShareButton'
import { SpotCard } from '@/components/SpotCard'
import { addPlace, BentPart, emptySetup, StrengthPanel, type Setup, type Shown } from '@/components/StrengthTest'
import { PreviewNote } from '@/components/VariantCard'
import { rememberAssembled, seenAssembled, useEffects, useMoment } from '@/lib/effects'
import { assemblyBounds, assemblyOrder, coupled, explodeOffsets, fasteningPoints, Kinematics, metres, partBox, toScene, transformMatrix } from '@/lib/kinematics'
import { axisLine, axisNow, base, jointOf, type Way } from '@/lib/joints'
import { humanize } from '@/lib/labels'
import { apart, type Pointer } from '@/lib/spot'
import { exaggeration, newtons, readResult } from '@/lib/strength'
import { saveFile } from '@/lib/save'
import { fmtQuantity, sig, toBase } from '@/lib/units'
import { usePreviewed } from '@/lib/variants'
import { api, useStudio } from '@/state/studio'
import { useUi } from '@/state/ui'
import { redo, undo, useUndo } from '@/state/undo'
import { readInterference } from '@/state/reducer'
import type { Assembly, Interference, Part, Quantity } from '@/types/forge'

type Axis = 'off' | 'x' | 'y' | 'z'
/** Assembly axes (Z-up) in scene coordinates. */
const AXES = { x: new Vector3(1, 0, 0), y: new Vector3(0, 0, -1), z: new Vector3(0, 1, 0) }

const takeBack = () => { const id = useStudio.getState().projectId; if (id) void undo((tool, args) => api.callTool(id, tool, args)) }
const doAgain = () => { const id = useStudio.getState().projectId; if (id) void redo((tool, args) => api.callTool(id, tool, args)) }

/** Takes back what the user changed by hand, and does it again: also with Ctrl+Z and Ctrl+Y. */
function UndoButton() {
  const { steps, undone, busy, error } = useUndo()
  const last = steps.at(-1)
  const next = undone.at(-1)
  useEffect(() => {
    const press = (e: KeyboardEvent) => {
      const typing = e.target instanceof HTMLElement && e.target.closest('input, textarea, select')
      if (!(e.ctrlKey || e.metaKey) || typing) return
      const key = e.key.toLowerCase()
      if (key === 'z' && !e.shiftKey) { e.preventDefault(); takeBack() }
      if (key === 'y' || (key === 'z' && e.shiftKey)) { e.preventDefault(); doAgain() }
    }
    window.addEventListener('keydown', press)
    return () => window.removeEventListener('keydown', press)
  }, [])
  if (!last && !next && !error) return null
  return <>
    <button className="btn" disabled={!last || busy} title={last ? `Undo: ${last.label} (Ctrl+Z)` : undefined} onClick={takeBack}><Icon name="undo" />Undo</button>
    <button className="btn" disabled={!next || busy} title={next ? `Redo: ${next.label} (Ctrl+Y)` : undefined} onClick={doAgain}><Icon name="redo" />Redo</button>
    {error && <span role="alert" className="text-sm text-bad">{error}</span>}
  </>
}

/** Before there's an assembly, parts stand side by side. */
function lineUp(ids: string[], parts: Record<string, Part>): Assembly {
  let x = 0
  return {
    name: 'parts', joints: [], actuators: [], loads: [],
    instances: ids.map((id) => {
      const s = partBox(parts[id])?.getSize(new Vector3()).x ?? 0.05
      const at = x + s / 2
      x += s + 0.02
      return { id, part_id: id, transform: { translation: { value: [at, 0, 0], unit: 'm' }, rotation: [1, 0, 0, 0] } }
    }),
  }
}

/** Overlaps from the last check. A long list isn't in the event, so it's read from the file the tool writes. */
function useInterference(): { list: Interference[]; unread: boolean } {
  const projectId = useStudio((s) => s.projectId)
  const list = useStudio((s) => s.view.interference)
  const missing = useStudio((s) => s.view.interferenceMissing)
  const [loaded, setLoaded] = useState<Interference[] | null>(null)
  useEffect(() => {
    setLoaded(null)
    if (!missing || !projectId) return
    let stale = false
    api.file(projectId, 'mechanical/sim/interference.json')
      .then((b) => { if (!stale) setLoaded(readInterference(JSON.parse(new TextDecoder().decode(b)))) }, () => undefined)
    return () => { stale = true }
  }, [missing, projectId])
  return { list: missing ? (loaded ?? none) : list, unread: missing && !loaded }
}
const none: Interference[] = []

const angle = (v: Quantity): Quantity => (v.unit === 'rad' ? { value: (v.value * 180) / Math.PI, unit: 'deg' } : v)
const poseText = (x: Interference): string =>
  Object.entries(x.joint_positions).map(([joint, v]) => `${humanize(joint).toLowerCase()} at ${fmtQuantity(angle(v))}`).join(', ')

export default function CadView() {
  const { view, shown: previewed } = usePreviewed(useStudio((s) => s.view))
  const selection = useUi((s) => s.selection)
  const [explode, setExplode] = useState(0)
  const [axis, setAxis] = useState<Axis>('off')
  const [cut, setCut] = useState(0.5)
  const [dims, setDims] = useState(false)
  const [fitKey, setFitKey] = useState(0)
  /** Pointing: the next click on a part marks a place to ask about. */
  const [pointing, setPointing] = useState(false)
  const [asking, setAsking] = useState(false)
  const spot = useUi((s) => s.spot)
  const mark = (at: Pointer | null) => { setAsking(!!at); useUi.getState().set({ spot: at }) }
  /** Measuring: the last two places that were clicked. They stay on their parts when those move. */
  const [ruler, setRuler] = useState<{ id: string; point: Vector3 }[] | null>(null)
  // On a part that was made anew, the places may be in the air now.
  useEffect(() => setRuler((r) => r && []), [view.partVersion])
  useEffect(() => setRuler((r) => (r?.some((x) => !view.assembly?.instances.some((i) => i.id === x.id) && !view.parts[x.id]) ? [] : r)), [view.assembly, view.parts])
  /** Testing: clicks mark where a part is held and pushed. */
  const [setup, setSetup] = useState<Setup | null>(null)
  const [tested, setTested] = useState<Shown | null>(null)
  const [bend, setBend] = useState(1)
  const byHand = useByHand()
  const [adding, setAdding] = useState(false)
  const showTest = useCallback((s: Shown | null) => { setTested(s); if (s) { setBend(exaggeration(s.result)); setExplode(0) } }, [])
  const closeTest = () => { setSetup(null); setTested(null); useUi.getState().set({ strengthRun: null }) }
  const groups = useRef(new Map<string, Group>())
  const { list: overlaps, unread } = useInterference()
  /** The overlap whose pose is shown. The check also moves the joints, so parts can be clear of each other at home. */
  const [posed, setPosed] = useState<Interference | null>(null)
  useEffect(() => setPosed(null), [overlaps])
  /** Joints that the user moves by hand, to try them. */
  const tried = useUi((s) => s.tried)
  const axisPlan = useUi((s) => s.axisPlan)
  useEffect(() => () => useUi.getState().set({ tried: {}, axisPlan: null }), [])
  const effects = useEffects()
  // The parts come together by themselves: once for a model that is new to the user, and when the agent has finished it.
  const projectId = useStudio((s) => s.projectId)
  const past = useStudio((s) => s.replay !== null)
  const [assembling, setAssembling] = useState<{ n: number; why: 'new' | 'finished' } | null>(null)
  /** Also before places are clicked: a click must not go past a part that is still on its way. */
  const stop = useCallback(() => {
    if (assembling && !past && projectId && view.assembly) rememberAssembled(projectId, view.assembly) // also when skipped
    setAssembling(null)
  }, [assembling, past, projectId, view.assembly])
  const begin = () => assembling?.why === 'finished' || !projectId || !view.assembly || !seenAssembled(projectId, view.assembly)
  const looked = useRef(false)
  useLayoutEffect(() => {
    if (looked.current || past || !projectId || !view.assembly?.instances.length) return
    looked.current = true
    // While the agent is adding parts, each one is built in its place instead.
    const arriving = view.assembly.instances.some((i) => Date.now() - (view.fresh[`inst:${i.id}`] ?? 0) < 2000)
    if (effects !== 'none' && !arriving && !seenAssembled(projectId, view.assembly)) setAssembling({ n: Date.now(), why: 'new' })
  }, [effects, past, projectId, view.assembly, view.fresh])
  const finished = useMoment(view.fresh['asked:G4'])
  useEffect(() => {
    if (!finished || effects === 'none' || !view.assembly?.instances.length) return
    setExplode(0); setPosed(null); setAssembling({ n: Date.now(), why: 'finished' })
  }, [finished]) // eslint-disable-line

  const assembly = useMemo(
    () => (view.assembly?.instances.length ? view.assembly : lineUp(view.partOrder, view.parts)),
    [view.assembly, view.partOrder, view.parts],
  )
  const bounds = useMemo(() => assemblyBounds(assembly, view.parts), [assembly, view.parts])
  const offsets = useMemo(() => explodeOffsets(assembly, view.parts), [assembly, view.parts])
  const order = useMemo(() => assemblyOrder(assembly), [assembly])
  const fastened = useMemo(() => fasteningPoints(assembly, view.parts), [assembly, view.parts])
  const homes = useMemo(() => {
    const moving = assembly.joints.filter((j) => tried[j.id] !== undefined)
    if (!posed && !moving.length) return new Map(assembly.instances.map((i) => [i.id, transformMatrix(i.transform)]))
    const q = posed ? new Map(Object.entries(posed.joint_positions).map(([id, v]) => [id, toBase(v)])) : new Map(moving.map((j) => [j.id, base(j.kind as Way, tried[j.id]!)]))
    return new Kinematics(assembly).pose(coupled(assembly, q))
  }, [assembly, posed, tried])
  const place = useCallback((id: string) => {
    const m = homes.get(id)?.clone() ?? new Matrix4()
    const o = offsets.get(id)
    return o && explode ? m.premultiply(new Matrix4().makeTranslation(o.clone().multiplyScalar(explode))) : m
  }, [homes, offsets, explode])

  /** What the camera has to show, so that spread parts stay in view. */
  const shown = useMemo(() => {
    if (!explode) return bounds
    const all = new Box3()
    for (const i of assembly.instances) {
      const b = partBox(view.parts[i.part_id])
      if (b) all.union(b.applyMatrix4(place(i.id)))
    }
    return all
  }, [assembly, view.parts, bounds, place, explode])

  const range = useMemo((): [number, number] => {
    if (axis === 'off' || bounds.isEmpty()) return [0, 1]
    const a = bounds.min.dot(AXES[axis])
    const b = bounds.max.dot(AXES[axis])
    return [Math.min(a, b), Math.max(a, b)]
  }, [axis, bounds])
  const cutAt = range[0] + (range[1] - range[0]) * cut
  const clip = useMemo(() => (axis === 'off' ? null : new Plane(AXES[axis].clone().negate(), cutAt)), [axis, cutAt])

  const selected = selection?.kind === 'instance' ? selection.id : null
  const tones = useMemo(() => {
    const m = new Map<string, Tone>()
    if (selected) m.set(selected, 'selected')
    for (const x of posed ? [posed] : overlaps) { m.set(x.a, 'clash'); m.set(x.b, 'clash') }
    return m
  }, [selected, overlaps, posed])

  const marked = useMemo(() => {
    const i = spot && (assembly.instances.find((x) => x.id === spot.instanceId) ?? assembly.instances.find((x) => x.part_id === spot.partId))
    return i ? spot.point.clone().applyMatrix4(place(i.id)) : null
  }, [spot, assembly, place])
  // What isn't the real part now can't be asked about.
  const canPoint = !past && !previewed
  const pick = (id: string, point: Vector3, corner: Vector3 | null) => {
    if (ruler) { setRuler([...(ruler.length === 2 ? [] : ruler), { id, point: corner ?? point }]); return }
    useUi.getState().select({ kind: 'instance', id })
    const part = assembly.instances.find((i) => i.id === id)?.part_id
    if (setup && !tested && canPoint && part) { setSetup(addPlace(setup, { partId: part, instanceId: id, point })); return }
    if (pointing && canPoint && part) mark({ partId: part, instanceId: view.assembly?.instances.some((i) => i.id === id) ? id : null, point })
  }

  // A run that is opened from the activity list. Its part must still be there.
  const wanted = useUi((s) => s.strengthRun)
  const wantedFile = useStudio((s) => (wanted ? s.view.runs[wanted]?.run.results_ref : null))
  useEffect(() => {
    if (!wanted || !wantedFile || !projectId || tested?.runId === wanted) return
    let stale = false
    api.file(projectId, wantedFile).then((b) => {
      const result = readResult(b)
      const at = assembly.instances.find((i) => i.part_id === result.part_id)
      if (!stale && at) { setSetup((s) => s ?? emptySetup); showTest({ runId: wanted, instanceId: at.id, result }) }
    }, () => undefined)
    return () => { stale = true }
  }, [wanted, wantedFile, projectId]) // eslint-disable-line
  // A changed part makes the picture wrong.
  const testedVersion = view.partVersion[tested?.result.part_id ?? '']
  const versionShown = useRef<{ run: string; version: number | undefined } | null>(null)
  useEffect(() => {
    if (!tested) return
    if (versionShown.current?.run !== tested.runId) versionShown.current = { run: tested.runId, version: testedVersion }
    else if (versionShown.current.version !== testedVersion) { setTested(null); useUi.getState().set({ strengthRun: null }) }
  }, [tested, testedVersion])
  const strengthMarks = useMemo(() => {
    const on = (id: string | null, p: Vector3) => p.clone().applyMatrix4(place(id ?? ''))
    if (tested) return [{ key: 'weak', at: on(tested.instanceId, new Vector3(tested.result.weakest[0], tested.result.weakest[2], -tested.result.weakest[1]).divideScalar(1000)), text: 'Weakest place' }]
    return [
      ...(setup?.held ?? []).map((h, n) => ({ key: `h${n}`, at: on(h.at.instanceId, h.at.point), text: `Held ${n + 1}` })),
      ...(setup?.pushes ?? []).map((p, n) => ({ key: `p${n}`, at: on(p.at.instanceId, p.at.point), text: newtons(p) ? `${p.amount} ${p.unit}` : `Push ${n + 1}` })),
    ]
  }, [tested, setup, place])

  const measured = useMemo(() => (ruler ?? []).filter((r) => homes.has(r.id)).map((r) => r.point.clone().applyMatrix4(place(r.id))), [ruler, homes, place])
  const distance = measured.length === 2 ? apart(measured[0]!, measured[1]!) : null
  const inMm = (v: number) => `${Math.round(v * 100) / 100} mm`

  const boxOf = (id: string): Box3 | null => {
    const i = assembly.instances.find((x) => x.id === id)
    return (i && partBox(view.parts[i.part_id])?.applyMatrix4(place(id))) ?? null
  }
  /** Around or along what the selected part moves, or would move. */
  const axisOf = (): [Vector3, Vector3] | null => {
    if (assembling || explode || !selected) return null
    const plan = axisPlan?.instance === selected ? axisPlan : null
    const joint = jointOf(assembly, selected)
    if (plan) return axisLine(metres({ value: plan.at, unit: 'mm' }), toScene(plan.axis), boxOf(selected))
    if (!joint || joint.kind === 'fixed') return null
    const now = axisNow(assembly, metres(joint.origin), toScene(joint.axis).normalize(), joint.parent, homes)
    return axisLine(now.at, now.way, boxOf(selected))
  }
  const axisEnds = canPoint ? axisOf() : null
  const dimBox = dims ? (selected ? boxOf(selected) : explode === 0 ? bounds : null) : null
  /** The part's name, plus the instance when the same part is used more than once. */
  const nameOf = (id: string) => {
    const part = assembly.instances.find((i) => i.id === id)?.part_id
    const name = view.parts[part ?? '']?.name ?? id
    return assembly.instances.filter((i) => i.part_id === part).length > 1 ? `${name} (${humanize(id).toLowerCase()})` : name
  }

  if (!view.partOrder.length) return (
    <div className="flex h-full"><div className="min-w-0 flex-1 overflow-y-auto"><Empty title="No parts yet">Each part will appear here as the agent makes it.
      {!past && byHand.canStart && <StartByHand />}
      {!past && byHand.open && !adding && <><br /><button className="btn btn-main mt-4" onClick={() => setAdding(true)}>Add a part…</button></>}</Empty></div>
      {adding && <AddShape onClose={() => setAdding(false)} />}</div>
  )
  return (
    <div className="flex h-full flex-col">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2 border-b border-edge bg-panel px-3 py-1.5 text-sm text-soft">
        <label className="flex items-center gap-2">Spread apart
          <input type="range" min={0} max={1} step={0.01} value={explode} onChange={(e) => { stop(); setExplode(Number(e.target.value)) }} className="w-28 accent-beam" />
        </label>
        <div className="flex items-center gap-2">Cut through
          <Segmented label="Cut through" value={axis} onChange={setAxis} options={[{ value: 'off', label: 'Off' }, { value: 'x', label: 'X' }, { value: 'y', label: 'Y' }, { value: 'z', label: 'Z' }]} />
          {axis !== 'off' && <>
            <input type="range" aria-label="Cut position" min={0} max={1} step={0.005} value={cut} onChange={(e) => setCut(Number(e.target.value))} className="w-28 accent-beam" />
            <span className="w-20 font-read text-xs">{sig(cutAt * 1000, 3)} mm</span>
          </>}
        </div>
        <button className={`btn ${dims ? 'btn-on' : ''}`} aria-pressed={dims} disabled={explode > 0 && !selected} title={explode > 0 && !selected ? 'Select a part to measure it while the parts are spread apart' : undefined} onClick={() => setDims(!dims)}>Dimensions</button>
        <button className={`btn ${ruler ? 'btn-on' : ''}`} aria-pressed={!!ruler} title="Click two places to see how far they are apart"
          onClick={() => { stop(); closeTest(); setPointing(false); mark(null); setRuler(ruler ? null : []) }}>Measure</button>
        <button className={`btn ${pointing ? 'btn-on' : ''}`} aria-pressed={pointing} disabled={!canPoint} title={canPoint ? 'Click a place on a part and tell the agent what to change there' : 'Go back to the real, live model first'}
          onClick={() => { stop(); closeTest(); setRuler(null); setPointing(!pointing); mark(null) }}>Point and ask</button>
        <button className={`btn ${setup ? 'btn-on' : ''}`} aria-pressed={!!setup} disabled={!canPoint && !setup} title={canPoint ? 'Push on a part and see how it bends, and whether it breaks' : 'Go back to the real, live model first'}
          onClick={() => { stop(); if (setup) closeTest(); else { setPointing(false); setRuler(null); mark(null); setSetup(emptySetup) } }}>Test strength</button>
        {byHand.open && canPoint && <button className={`btn ${adding ? 'btn-on' : ''}`} aria-pressed={adding} onClick={() => { closeTest(); setAdding(!adding) }}>Add a part…</button>}
        {canPoint && <GoOnByHand kind="mechanical" />}
        {!past && <UndoButton />}
        <div className="ml-auto flex flex-wrap items-center gap-2">
          <button className="btn px-2" aria-label="Save a picture" title="Save a picture of the model" onClick={() => void picture.take?.().then((p) => { if (p) saveFile('model.png', p) })}><Icon name="camera" /></button>
          <ShareButton assembly={assembly} parts={view.parts} order={view.partOrder} />
          <button className="btn" onClick={() => { stop(); setFitKey(fitKey + 1) }}><Icon name="fit" />Fit</button>
        </div>
      </div>
      <div className="flex min-h-0 flex-1">
      <div className={`relative min-w-0 flex-1 ${ruler || ((pointing || (setup && !tested)) && canPoint) ? 'cursor-crosshair' : ''}`} onPointerDown={stop} onWheel={stop} data-testid="cad-scene" data-assembling={!!assembling} data-instances={assembly.instances.length}>
        <Stage3D bounds={shown} fitKey={fitKey} onMiss={() => { useUi.getState().select(null); mark(null) }} label="3D model of the assembly">
          <Instances instances={assembly.instances} parts={view.parts} versions={view.partVersion} groups={groups} tones={tones} clip={clip}
            fresh={view.fresh} place={place} onPick={pick} instead={tested ? { id: tested.instanceId, node: <BentPart result={tested.result} bend={bend} /> } : undefined} />
          {assembling && <Assembling key={assembling.n} order={order} offsets={offsets} joints={fastened} place={place} groups={groups} calm={effects === 'few'} begin={begin} onDone={stop} />}
          {!assembling && strengthMarks.map((m) => <SceneLabel key={m.key} at={m.at} text={m.text} tone={tested ? 'bad' : 'plain'} />)}
          {marked && !assembling && <SceneLabel tone="spot" at={marked} text="" />}
          {!assembling && measured.map((at, n) => <SceneLabel key={`m${n}`} tone="spot" at={at} text="" />)}
          {!assembling && distance && <Ruler ends={[measured[0]!, measured[1]!]} text={inMm(distance.far)} />}
          {axisEnds && <AxisLine ends={axisEnds} />}
          {dimBox && !assembling && <Dimensions box={dimBox} />}
          {explode === 0 && !assembling && overlaps.filter((x) => (posed ? x === posed : !poseText(x))).map((x) => (
            <SceneLabel key={`${x.a}-${x.b}`} tone="bad" at={metres(x.center)} text={`Overlap ${fmtQuantity(x.volume)}`} />
          ))}
        </Stage3D>
        {pointing && canPoint && !asking && <p role="status" className="absolute bottom-3 left-1/2 -translate-x-1/2 rounded border border-beam bg-panel px-3 py-1.5 text-sm">Click the place on a part that you mean.</p>}
        {ruler && <p role="status" aria-label="Measured" className="absolute bottom-3 left-1/2 -translate-x-1/2 rounded border border-beam bg-panel px-3 py-1.5 text-sm">
          {distance ? <><strong>{inMm(distance.far)}</strong> apart. {(['X', 'Y', 'Z'] as const).map((k, i) => `${k} ${inMm(distance.along[i]!)}`).join(', ')}{explode > 0 && '. The parts are spread apart now.'}</>
            : measured.length ? 'Now click the second place.' : 'Click the first place. Near a corner, the corner is taken.'}</p>}
        {asking && spot && canPoint && <SpotCard at={spot} canDrill={byHand.open} onClose={() => { mark(null); setPointing(false) }} />}
        {previewed && <PreviewNote name={previewed.part.name} title={previewed.variant.title} />}
        <ul aria-label="Parts" className="absolute top-3 left-3 max-h-[70%] overflow-y-auto text-sm">
          {assembly.instances.map((i) => (
            <li key={i.id}><button onClick={() => useUi.getState().select({ kind: 'instance', id: i.id })}
              className={`flex items-center gap-1.5 rounded px-1.5 py-0.5 text-left ${selected === i.id ? 'chosen' : 'text-soft hover:text-ink'}`}>
              {tones.get(i.id) === 'clash' && <Icon name="warn" size={13} className="text-bad" />}{nameOf(i.id)}
            </button></li>
          ))}
        </ul>
        {(overlaps.length > 0 || unread) && (
          <div role="status" data-testid="overlaps" className="absolute bottom-3 left-3 max-h-[30%] max-w-md overflow-y-auto rounded border border-bad bg-panel px-3 py-2 text-sm">
            {unread && <p>The last check’s result couldn’t be shown here yet. Overlaps may be missing.</p>}
            {overlaps.map((x) => (
              <p key={`${x.a}-${x.b}`} className="py-0.5">{nameOf(x.a)} and {nameOf(x.b)} overlap by {fmtQuantity(x.volume)}
                {poseText(x) && <>, with {poseText(x)}. <button className="underline underline-offset-3" onClick={() => setPosed(posed === x ? null : x)}>{posed === x ? 'Back to the start position' : 'Show this position'}</button></>}</p>
            ))}
          </div>
        )}
      </div>
      {adding && !setup && <AddShape onClose={() => setAdding(false)} onAdded={() => setFitKey((n) => n + 1)} />}
      {setup && <StrengthPanel setup={setup} onSetup={setSetup} shown={tested} onShown={showTest} bend={bend} onBend={setBend} onClose={closeTest} />}
      </div>
    </div>
  )
}
