import { useEffect, useMemo, useState } from 'react'
import { errorText } from '@/lib/api'
import { across, along, AXIS, carriers, corners, gearOf, jointId, jointOf, through, travel, type AxisName, type Way } from '@/lib/joints'
import { api, useStudio } from '@/state/studio'
import { useUi } from '@/state/ui'
import { putBackJoint, remember, type Call } from '@/state/undo'
import type { Joint, PartInstance } from '@/types/forge'
import { Icon } from './ui'

const number = (text: string): number | null => {
  const n = Number(text.trim().replace(',', '.'))
  return text.trim() && Number.isFinite(n) ? n : null
}
const WAYS: Record<Way, string> = { revolute: 'It turns', prismatic: 'It slides', fixed: 'It’s fixed' }
const NAMES = ['X', 'Y', 'Z']

/** How a part moves: what carries it, around or along which axis, and how far. While the design is `locked`, the joint can
 * only be tried. */
export function Movement({ instance, locked = false }: { instance: PartInstance; locked?: boolean }) {
  const projectId = useStudio((s) => s.projectId)
  const assembly = useStudio((s) => s.live.assembly)
  const parts = useStudio((s) => s.live.parts)
  const [adding, setAdding] = useState(false)
  const [error, setError] = useState<string | null>(null)
  if (!assembly || !projectId) return null
  const joint = jointOf(assembly, instance.id)
  if (locked && !joint) return null
  const gear = gearOf(parts[instance.part_id], parts)
  const nameOf = (id: string | null) => {
    const i = assembly.instances.find((x) => x.id === id)
    if (!i) return 'the ground'
    const name = parts[i.part_id]?.name ?? i.id
    return assembly.instances.filter((x) => x.part_id === i.part_id).length > 1 ? `${name} (${i.id})` : name
  }
  const call = async (tool: string, args: object, label: string, back: Call[]): Promise<boolean> => {
    try { await api.callTool(projectId, tool, args); remember(label, back, [[tool, args]]); setError(null); return true } catch (e) { setError(errorText(e, 'That didn’t work.')); return false }
  }
  return (
    <section aria-label="Movement" className="mt-4 text-sm">
      <h3 className="font-semibold">Movement</h3>
      {joint ? <Moves key={JSON.stringify(joint)} joint={joint} on={nameOf(joint.parent)} nameOf={nameOf} locked={locked} call={call} remove={() => void call('assembly_remove', { kind: 'joint', id: joint.id }, 'Remove joint', putBackJoint(assembly, joint))} />
        : adding ? <NewJoint instance={instance} nameOf={nameOf} close={() => setAdding(false)}
          add={async (j) => { if (await call('assembly_add_joint', j, 'Add joint', [['assembly_remove', { kind: 'joint', id: j.id }]])) setAdding(false) }} />
          : <p className="mt-1.5"><button type="button" className="btn" onClick={() => { setError(null); setAdding(true) }}>Let it move…</button></p>}
      {gear && !locked && <AddGear instance={instance} gear={gear} />}
      {error && <p role="alert" className="mt-2 text-bad">{error}</p>}
    </section>
  )
}

type NewJointIn = Pick<Joint, 'id' | 'kind' | 'parent' | 'child' | 'origin' | 'axis' | 'limits'>

function NewJoint({ instance, nameOf, add, close }: { instance: PartInstance; nameOf: (id: string | null) => string; add: (j: NewJointIn) => Promise<void>; close: () => void }) {
  const assembly = useStudio((s) => s.live.assembly)!
  const part = useStudio((s) => s.live.parts[instance.part_id])
  const others = carriers(assembly, instance.id)
  const [way, setWay] = useState<Way>('revolute')
  const [parent, setParent] = useState(others[0]?.id ?? '')
  const [axis, setAxis] = useState<AxisName>('z')
  const box = useMemo(() => corners(part, instance), [part, instance])
  const [spot, setSpot] = useState<[number, number] | null>([0.5, 0.5])
  const [typed, setTyped] = useState<string[]>([])
  const [limits, setLimits] = useState(['', ''])
  const [busy, setBusy] = useState(false)
  const [right, up] = across(axis)
  const chosen = box && spot ? through(box, axis, spot[0], spot[1]) : [0, 0, 0]
  const at = chosen.map((v, i) => (typed[i] === undefined ? v : number(typed[i]!) ?? NaN))
  const ends = limits.map((t) => (t.trim() ? number(t) : null))
  const some = limits.some((t) => t.trim())
  const wrong = some && (ends[0] === null || ends[1] === null || ends[0]! >= ends[1]!)
  const good = at.every(Number.isFinite) && (way === 'fixed' || !wrong)
  // The 3D model shows the axis while it's being chosen.
  const [x, y, z] = at as [number, number, number]
  useEffect(() => {
    useUi.getState().set({ axisPlan: way !== 'fixed' && [x, y, z].every(Number.isFinite) ? { instance: instance.id, at: [x, y, z], axis: AXIS[axis] } : null })
    return () => useUi.getState().set({ axisPlan: null })
  }, [way, axis, x, y, z, instance.id])
  const unit = way === 'revolute' ? 'deg' : 'mm'
  const save = async () => {
    setBusy(true)
    await add({ id: jointId(assembly, instance.id), kind: way, parent: parent || null, child: instance.id, origin: { value: [x, y, z], unit: 'mm' }, axis: AXIS[axis],
      limits: way !== 'fixed' && some ? { lower: { value: ends[0]!, unit }, upper: { value: ends[1]!, unit } } : null })
    setBusy(false)
  }
  return (
    <form aria-label="New joint" className="mt-1.5 rounded border border-edge2 bg-raised p-2.5" onSubmit={(e) => { e.preventDefault(); void save() }}>
      <div role="radiogroup" aria-label="How it moves" className="flex flex-wrap gap-x-4 gap-y-1">{(Object.keys(WAYS) as Way[]).map((w) => <label key={w} className="flex items-center gap-1.5"><input type="radio" className="accent-beam" checked={way === w} onChange={() => { setWay(w); setLimits(['', '']) }} />{WAYS[w]}</label>)}</div>
      <label className="mt-2 block text-soft">On<select aria-label="On" className="field mt-0.5 text-ink" value={parent} onChange={(e) => setParent(e.target.value)}>{others.map((i) => <option key={i.id} value={i.id}>{nameOf(i.id)}</option>)}<option value="">The ground</option></select></label>
      {way !== 'fixed' && <>
        <label className="mt-2 block text-soft">{way === 'revolute' ? 'Around' : 'Along'}<select aria-label={way === 'revolute' ? 'Around' : 'Along'} className="field mt-0.5 text-ink" value={axis} onChange={(e) => { setAxis(e.target.value as AxisName); setTyped([]); setSpot([0.5, 0.5]) }}>{(['x', 'y', 'z'] as const).map((v) => <option key={v} value={v}>{v.toUpperCase()}</option>)}</select></label>
        {way === 'revolute' && <div className="mt-2 flex items-center gap-3">
          {box && <div>
            <div role="radiogroup" aria-label="Where the axis goes through the part" className="grid w-fit grid-cols-3 gap-2.5 rounded border border-edge2 p-2.5">{[1, 0.5, 0].flatMap((u) => [0, 0.5, 1].map((r) => {
              const on = !typed.length && spot?.[0] === r && spot[1] === u
              return <button key={`${r} ${u}`} type="button" role="radio" aria-checked={on} aria-label={spotName(r, u)} title={spotName(r, u)} onClick={() => { setTyped([]); setSpot([r, u]) }} className={`size-3.5 rounded-full border ${on ? 'border-beam bg-beam' : 'border-soft hover:border-beam'}`} />
            }))}</div>
            <p className="mt-0.5 text-center text-xs text-soft">{NAMES[right]} →, {NAMES[up]} ↑</p>
          </div>}
          <div className="grid flex-1 gap-1.5">{[right, up].map((i) => <label key={i} className="flex items-center gap-2 text-soft">{NAMES[i]}<input aria-label={`Axis at ${NAMES[i]} (mm)`} className="field py-0.5 text-right font-read text-ink" inputMode="decimal" value={typed[i] ?? String(chosen[i])} onChange={(e) => { const next = [...typed]; next[i] = e.target.value; setTyped(next) }} />mm</label>)}</div>
        </div>}
        <Limits unit={unit} limits={limits} onChange={setLimits} />
      </>}
      <div className="mt-2.5 flex gap-1.5"><button className="btn btn-main" disabled={busy || !good}>Save</button><button type="button" className="btn" onClick={close}>Cancel</button></div>
    </form>
  )
}

const spotName = (right: number, up: number): string => {
  const words = [{ 0: 'bottom', 0.5: '', 1: 'top' }[up], { 0: 'left', 0.5: '', 1: 'right' }[right]].filter(Boolean).join(' ')
  return words ? `At the ${words}` : 'Through the middle'
}

function Limits({ unit, limits, onChange }: { unit: 'deg' | 'mm'; limits: string[]; onChange: (l: string[]) => void }) {
  return (
    <div className="mt-2 text-soft">How far ({unit === 'deg' ? 'degrees' : 'mm'}), from where it is now
      <div className="mt-0.5 flex items-center gap-2">{['From', 'To'].map((label, i) => <input key={label} aria-label={label} className="field py-0.5 text-right font-read text-ink" inputMode="decimal" value={limits[i]} placeholder={unit === 'deg' ? 'any' : '?'} onChange={(e) => onChange(limits.map((v, k) => (k === i ? e.target.value : v)))} />)}</div>
    </div>
  )
}

/** The joint that is there: try it, change how far it goes, or take it away. */
function Moves({ joint, on, nameOf, locked, call, remove }: { locked: boolean; joint: Joint; on: string; nameOf: (id: string | null) => string; call: (tool: string, args: object, label: string, back: Call[]) => Promise<boolean>; remove: () => void }) {
  const projectId = useStudio((s) => s.projectId)
  const tried = useUi((s) => s.tried[joint.id])
  const assembly = useStudio((s) => s.live.assembly)!
  const coupled = useMemo(() => along(assembly, joint.id), [assembly, joint.id])
  const kind = joint.kind as Way
  const range = travel(joint)
  const [limits, setLimits] = useState(joint.limits ? range.map(String) : ['', ''])
  const [playing, setPlaying] = useState(false)
  const [checked, setChecked] = useState<string | null>(null)
  const unit = kind === 'revolute' ? 'deg' : 'mm'
  const value = tried ?? 0
  const show = (v: number | null) => {
    // Only one of the joints that are geared together can say where all of them are.
    const rest = Object.fromEntries(Object.entries(useUi.getState().tried).filter(([id]) => id !== joint.id && !coupled.has(id)))
    useUi.getState().set({ tried: v === null ? rest : { ...rest, [joint.id]: v } })
  }
  const [low, high] = range
  useEffect(() => {
    if (!playing) return
    const start = performance.now()
    let frame = 0
    const step = (now: number) => {
      // There and back again in four seconds, softly at both ends.
      const v = low + (high - low) * (0.5 - 0.5 * Math.cos(((now - start) / 4000) * 2 * Math.PI))
      useUi.getState().set({ tried: { ...useUi.getState().tried, [joint.id]: v } })
      frame = requestAnimationFrame(step)
    }
    frame = requestAnimationFrame(step)
    return () => cancelAnimationFrame(frame)
  }, [playing, low, high, joint.id])
  const ends = limits.map((t) => (t.trim() ? number(t) : null))
  const some = limits.some((t) => t.trim())
  const wrong = some && (ends[0] === null || ends[1] === null || ends[0]! >= ends[1]!)
  const same = joint.limits ? ends[0] === range[0] && ends[1] === range[1] : !some
  const save = () => {
    const before = joint.limits ? { id: joint.id, limits: joint.limits } : { id: joint.id, clear: ['limits'] }
    const next = some ? { id: joint.id, limits: { lower: { value: ends[0]!, unit }, upper: { value: ends[1]!, unit } } } : { id: joint.id, clear: ['limits'] }
    void call('assembly_update_joint', next, 'Change joint', [['assembly_update_joint', before]])
  }
  const check = async () => {
    setChecked('Checking…')
    setPlaying(false)
    show(null)
    try {
      const { report } = (await api.callTool(projectId!, 'assembly_check_interference', { sweep_steps: 13 })) as { report: { interferences: unknown[] } }
      setChecked(report.interferences.length ? 'Something bumps. The 3D model lists where.' : 'Nothing bumps into anything.')
    } catch (e) { setChecked(errorText(e, 'That couldn’t be checked.')) }
  }
  return (
    <div className="mt-1.5">
      <p>{WAYS[kind]} on {on}.</p>
      {[...coupled].map(([id, times]) => { const other = assembly.joints.find((j) => j.id === id); return other && <p key={id} className="text-soft">{nameOf(other.child)} {other.kind === 'prismatic' ? 'slides along' : `turns ${speed(times)}`}.</p> })}
      {kind !== 'fixed' && <>
        <div className="mt-2 flex items-center gap-2">
          <button type="button" className="btn px-2" aria-label={playing ? 'Stop' : 'Play the movement'} onClick={() => { if (!playing) show(value); setPlaying(!playing) }}><Icon name={playing ? 'pause' : 'play'} /></button>
          <input type="range" aria-label="Try it" className="min-w-0 flex-1 accent-beam" min={low} max={high} step={(high - low) / 200} value={value} onChange={(e) => { setPlaying(false); show(Number(e.target.value)) }} />
          <span className="w-16 text-right font-read text-xs">{Math.round(value)} {unit === 'deg' ? '°' : 'mm'}</span>
        </div>
        {tried !== undefined && !playing && <button type="button" className="mt-1 underline underline-offset-3" onClick={() => show(null)}>Back to the start</button>}
        {!locked && <Limits unit={unit} limits={limits} onChange={setLimits} />}
        {!same && <button type="button" className="btn btn-main mt-2" disabled={wrong} onClick={save}>Save how far</button>}
      </>}
      <div className="mt-2.5 flex flex-wrap gap-1.5">
        {kind !== 'fixed' && <button type="button" className="btn" disabled={checked === 'Checking…'} onClick={() => void check()}>Does it bump into anything?</button>}
        {!locked && <button type="button" className="btn" onClick={() => { show(null); remove() }}><Icon name="bin" />{kind === 'fixed' ? 'Let go' : 'Stop it moving'}</button>}
      </div>
      {checked && <p role="status" className="mt-2 text-soft">{checked}</p>}
    </div>
  )
}

/** Such as "2.5 times slower, the other way round". */
function speed(times: number): string {
  const size = Math.abs(times)
  const text = (v: number) => String(Math.round(v * 100) / 100)
  return `${Math.abs(size - 1) < 1e-6 ? 'as fast' : size < 1 ? `${text(1 / size)} times slower` : `${text(size)} times faster`}, ${times < 0 ? 'the other way round' : 'the same way round'}`
}

function AddGear({ instance, gear }: { instance: PartInstance; gear: { teeth: number; module: number } }) {
  const projectId = useStudio((s) => s.projectId)
  const [open, setOpen] = useState(false)
  const [teeth, setTeeth] = useState(String(gear.teeth * 2))
  const [direction, setDirection] = useState('0')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [count, angle] = [number(teeth), number(direction)]
  const good = count !== null && Number.isInteger(count) && count > 0 && angle !== null
  const add = async () => {
    const args = { instance_id: instance.id, teeth: count, direction: { value: angle, unit: 'deg' } }
    setBusy(true)
    setError(null)
    try {
      const made = (await api.callTool(projectId!, 'assembly_add_gear', args)) as { instance_id: string; joints: string[] }
      // Its own joint and the coupling go away with it. The third one was made for the first gear.
      const own: Call[] = made.joints.length > 2 ? [['assembly_remove', { kind: 'joint', id: made.joints[0]! }]] : []
      remember('Add gear', [['assembly_remove', { kind: 'instance', id: made.instance_id }], ...own], [['assembly_add_gear', args]])
      useUi.getState().select({ kind: 'instance', id: made.instance_id })
    } catch (e) { setError(errorText(e, 'That didn’t work.')) }
    setBusy(false)
  }
  if (!open) return <p className="mt-2"><button type="button" className="btn" onClick={() => setOpen(true)}>Add a gear that meshes…</button></p>
  return (
    <form aria-label="Meshing gear" className="mt-2 rounded border border-edge2 bg-raised p-2.5" onSubmit={(e) => { e.preventDefault(); void add() }}>
      <div className="grid grid-cols-2 gap-2">
        <label className="text-soft">Teeth<input className="field mt-0.5 text-right font-read text-ink" inputMode="numeric" value={teeth} onChange={(e) => setTeeth(e.target.value)} /></label>
        <label className="text-soft">Direction (degrees)<input className="field mt-0.5 text-right font-read text-ink" inputMode="decimal" value={direction} onChange={(e) => setDirection(e.target.value)} /></label>
      </div>
      {good && <p className="mt-1.5 text-soft">It turns {speed(-gear.teeth / count)}. The axles are {Math.round(((gear.teeth + count) * gear.module) / 2 * 100) / 100} mm apart.</p>}
      <div className="mt-2.5 flex gap-1.5"><button className="btn btn-main" disabled={busy || !good}>{busy ? 'Making it…' : 'Add it'}</button><button type="button" className="btn" onClick={() => setOpen(false)}>Cancel</button></div>
      {error && <p role="alert" className="mt-2 text-bad">{error}</p>}
    </form>
  )
}
