import { useEffect, useMemo, useRef, useState } from 'react'
import { Matrix4, Quaternion, Vector3 } from 'three'
import { errorText } from '@/lib/api'
import { besideMove, corners, WHERE, type Where } from '@/lib/joints'
import { assemblyBounds, transformMatrix } from '@/lib/kinematics'
import { humanize, materialName } from '@/lib/labels'
import { drawable, pathOf } from '@/lib/sketch'
import { isQuantity, prettyUnit } from '@/lib/units'
import { api, useStudio } from '@/state/studio'
import { useUi } from '@/state/ui'
import { drillAgain, putBack, remember, type Call } from '@/state/undo'
import type { EdgeWork, Hollow, Params, PartInstance, Scalar } from '@/types/forge'
import { Movement } from './Movement'
import { SketchPad, type Sketch } from './SketchPad'
import { Icon } from './ui'

const number = (text: string): number | null => {
  const n = Number(text.trim().replace(',', '.'))
  return text.trim() && Number.isFinite(n) ? n : null
}

/** Whether the user may change 3D parts now, and if not, whether they can start without an agent. */
export function useByHand(): { open: boolean; canStart: boolean } {
  const project = useStudio((s) => s.live.project)
  if (!project || project.pending_gate) return { open: false, canStart: false }
  const before = ({ mechanical: 'G1', case: 'G2', full: 'G3', circuit: null } as const)[project.kind] // the approval that opens 3D design
  return { open: !!before && !!project.approved_gates[before] && !project.approved_gates.G4, canStart: !project.approved_gates.G1 }
}

/** The way into 3D design without an agent. Pressing the button is the user's own approval of their concept. */
export function StartByHand() {
  const projectId = useStudio((s) => s.projectId)
  const [size, setSize] = useState('200')
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const start = async () => {
    setBusy(true)
    try { await api.startByHand(projectId!, 'mechanical', number(size)!) } catch (e) { setError(errorText(e, 'That didn’t work.')); setBusy(false) }
  }
  return (
    <form className="mt-5 rounded border border-edge bg-panel p-4 text-left text-sm" onSubmit={(e) => { e.preventDefault(); void start() }}>
      <h3 className="text-base font-semibold text-ink">Or build it yourself</h3>
      <p className="mt-1">Put parts together from ready-made shapes, move them and drill holes. This makes it a project with only 3D parts.</p>
      <label className="mt-3 flex items-center gap-2">It may be at most <input className="field w-20 text-right font-read" inputMode="decimal" aria-label="Largest size" value={size} onChange={(e) => setSize(e.target.value)} /> mm long in any direction</label>
      <button className="btn btn-main mt-3" disabled={busy || !((number(size) ?? 0) > 0)}>Start by hand</button>
      {error && <p role="alert" className="mt-2 text-bad">{error}</p>}
    </form>
  )
}

/** For a design that is there already but whose concept isn't approved, such as a copy: approves the concept, like `StartByHand`. */
export function GoOnByHand({ kind }: { kind: 'circuit' | 'mechanical' }) {
  const project = useStudio((s) => s.live.project)
  const { canStart } = useByHand()
  const [error, setError] = useState<string | null>(null)
  if (!canStart || project?.kind !== kind) return null
  return <>
    <button className="btn" title="The concept is your own then, and you can change the design" onClick={() => void api.startByHand(project.id, kind).then(() => setError(null), (e) => setError(errorText(e, 'That didn’t work.')))}>Go on without an agent</button>
    {error && <span role="alert" className="text-bad">{error}</span>}
  </>
}

interface Generator {
  name: string; title: string; category: string; description: string; simplified: string; default_material: string
  params: { name: string; kind: 'length' | 'angle' | 'number' | 'integer' | 'text'; default: Scalar }[]
}
const GROUPS: Record<string, string> = { structure: 'Shapes and brackets', everyday: 'Wheels, knobs, trays', motion: 'Gears, shafts, bearings', fastener: 'Screws, nuts, pins', motor: 'Motors and horns' }
const MATERIALS = ['pla', 'petg', 'abs', 'nylon', 'aluminium', 'steel', 'stainless_steel', 'brass', 'acrylic', 'rubber']

/** The choice in the list that isn't a shape: a STEP model or an SVG drawing from the user's computer. */
const OWN = 'own-file'
const mm = (name: string, value: number): Generator['params'][number] => ({ name, kind: 'length', default: { value, unit: 'mm' } })
const OWN_FILE: Omit<Generator, 'params'> = { name: OWN, title: 'A file of your own', category: '', description: 'A 3D model (.step), such as makers offer for their motors and sensors, or a drawing (.svg). It’s opened safely, without access to anything else.', simplified: '', default_material: 'pla' }
const OWN_KINDS = {
  step: { params: [{ name: 'scale', kind: 'number', default: 1 }] as Generator['params'], hint: 'Scale 1 keeps the size that the file says. If it was drawn in inches by mistake, use 25.4.' },
  svg: { params: [mm('width', 50), mm('thickness', 3), mm('wall', 0), mm('base', 0)], hint: 'Dark areas become material, white ones holes. Wall above 0 makes only a wall around the drawing, as for a cookie cutter. Base puts a plate below it, as for a stamp or a sign.' },
}
const DRAWN = 'own-drawing'
const DRAWN_FILE: Omit<Generator, 'params'> = { name: DRAWN, title: 'My shape', category: '', description: 'Draw the outline yourself. It becomes a plate, or a round part such as a bowl, a vase or a knob.', simplified: '', default_material: 'pla' }
const SPUN: Generator['params'] = [mm('width', 25), mm('inner_radius', 0)]
const kindOf = (file: File | null) => (!file ? null : /\.svg$/i.test(file.name) ? 'svg' : 'step')

/** Adds a ready-made shape or the user's own file, and puts it beside what is already there. */
export function AddShape({ onClose, onAdded }: { onClose: () => void; onAdded?: () => void }) {
  const projectId = useStudio((s) => s.projectId)
  const parts = useStudio((s) => s.live.parts)
  const assembly = useStudio((s) => s.live.assembly)
  const [list, setList] = useState<Generator[] | null>(null)
  const [chosen, setChosen] = useState('box')
  const [name, setName] = useState('')
  const [material, setMaterial] = useState('')
  const [texts, setTexts] = useState<Record<string, string>>({})
  const [file, setFile] = useState<File | null>(null)
  const [sketch, setSketch] = useState<Sketch | null>(null)
  const [drawing, setDrawing] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  useEffect(() => { api.callTool(projectId!, 'cad_list_generators', {}).then((r) => setList((r as { generators: Generator[] }).generators), (e) => setError(errorText(e, 'The shapes can’t be shown.'))) }, [projectId])
  const own = chosen === OWN
  const fileKind = kindOf(file)
  const drawn = chosen === DRAWN
  const g = drawn ? { ...DRAWN_FILE, params: !sketch ? [] : sketch.spin ? SPUN : OWN_KINDS.svg.params } : own ? { ...OWN_FILE, title: file?.name.replace(/\.\w+$/, '').slice(0, 60) || OWN_FILE.title, params: fileKind ? OWN_KINDS[fileKind].params : [] } : list?.find((x) => x.name === chosen)
  const bad = g?.params.some((p) => p.kind !== 'text' && texts[p.name]?.trim() && number(texts[p.name]!) === null)
  const add = async () => {
    if (!g || (own && !file) || (drawn && !sketch)) return
    setBusy(true)
    setError(null)
    const title = name.trim() || g.title
    const base = title.toLowerCase().normalize('NFKD').replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 40) || g.name
    const taken = new Set([...Object.keys(parts), ...(assembly?.instances.map((i) => i.id) ?? [])])
    let id = base
    for (let n = 2; taken.has(id); n++) id = `${base}-${n}`
    const parameters: Params = {}
    for (const p of g.params) {
      const text = texts[p.name]?.trim()
      if (!text) continue
      parameters[p.name] = p.kind === 'text' ? text : isQuantity(p.default) ? { value: number(text)!, unit: p.default.unit } : number(text)!
    }
    try {
      const from = drawn ? { drawing: sketch!.svg, spin: sketch!.spin } : own ? { file: await api.keepImport(projectId!, file!) } : { generator: g.name }
      const made = (await api.callTool(projectId!, own || drawn ? 'cad_import_file' : 'cad_create_part', { part_id: id, name: title, ...from, parameters, ...(material ? { material } : {}) })) as { part: { bounding_box: { min: { value: number[] }; max: { value: number[] } } | null } }
      // Beside everything else, standing on the table.
      const box = made.part.bounding_box
      const all = assembly?.instances.length ? assemblyBounds(assembly, parts) : null
      const x = all && box ? all.max.x * 1000 + 10 - box.min.value[0]! : 0
      const z = box ? -box.min.value[2]! : 0
      const add = { id, part_id: id, transform: { translation: { value: [Math.round(x * 10) / 10, 0, Math.round(z * 1000) / 1000], unit: 'mm' }, rotation: [1, 0, 0, 0] } }
      await api.callTool(projectId!, 'assembly_add_part', add)
      remember(`Add ${title}`, [['assembly_remove', { kind: 'instance', id }]], [['assembly_add_part', add]])
      useUi.getState().select({ kind: 'instance', id })
      onAdded?.()
      onClose()
    } catch (e) { setError(errorText(e, 'The part wasn’t added.')); setBusy(false) }
  }
  return (
    <form aria-label="Add a part" className="flex w-80 shrink-0 flex-col overflow-y-auto border-l border-edge bg-panel px-3 py-2.5 text-sm" onSubmit={(e) => { e.preventDefault(); void add() }}>
      <div className="flex items-center"><h2 className="text-base font-semibold">Add a part</h2><button type="button" className="btn ml-auto" aria-label="Close" onClick={onClose}><Icon name="cross" /></button></div>
      <label className="mt-2">Shape
        <select className="field mt-1" value={chosen} onChange={(e) => { setChosen(e.target.value); setTexts({}) }}>
          {Object.entries(GROUPS).map(([category, title]) => <optgroup key={category} label={title}>{list?.filter((x) => x.category === category).map((x) => <option key={x.name} value={x.name}>{x.title}</option>)}</optgroup>)}
          <optgroup label="From your computer"><option value={OWN}>{OWN_FILE.title}</option></optgroup>
          <optgroup label="Made by you"><option value={DRAWN}>Draw a shape</option></optgroup>
        </select></label>
      {g && <p className="mt-1.5 text-soft">{g.description}</p>}
      {drawn && sketch && <div className="mt-3 w-40 rounded border border-edge bg-screen [&>svg]:stroke-beam" aria-label="Your drawing" role="img">
        <svg viewBox={`0 0 ${sketch.size} ${sketch.size}`}>{drawable(sketch.outlines).map((o, i) => <path key={i} d={pathOf(o, ([x, y]) => [x, sketch.size - y], sketch.spin)} fill="none" strokeWidth={sketch.size / 80} />)}</svg></div>}
      {drawn && <button type="button" className="btn mt-3 self-start" onClick={() => setDrawing(true)}>{sketch ? 'Change the drawing…' : 'Draw…'}</button>}
      {drawing && <SketchPad start={sketch} onClose={() => setDrawing(false)} onDone={(s) => {
        setSketch(s)
        setTexts(s.spin ? { width: String(s.width), inner_radius: String(s.inner) } : { ...texts, width: String(s.width) })
        setDrawing(false)
      }} />}
      {own && <label className="btn mt-3 w-fit max-w-full cursor-pointer focus-within:outline-2 focus-within:outline-beam"><span className="truncate">{file?.name ?? 'Choose a file…'}</span>
        <input type="file" aria-label="File" accept=".step,.stp,.svg" className="sr-only" onChange={(e) => { const next = e.target.files?.[0]; e.target.value = ''; if (next) { setFile(next); setTexts({}); setError(null) } }} /></label>}
      <label className="mt-3">Name<input className="field mt-1" value={name} placeholder={g?.title} maxLength={60} onChange={(e) => setName(e.target.value)} /></label>
      <label className="mt-3">Material<select className="field mt-1" value={material} onChange={(e) => setMaterial(e.target.value)}><option value="">{g ? `Usual: ${materialName(g.default_material).replace(/^[A-Z](?=[a-z])/, (c) => c.toLowerCase())}` : ''}</option>{MATERIALS.map((m) => <option key={m} value={m}>{materialName(m)}</option>)}</select></label>
      <div className="mt-3 grid grid-cols-2 gap-x-3 gap-y-2">{g?.params.map((p) => (
        <label key={p.name} className="flex flex-col justify-end"><span>{humanize(p.name)}{isQuantity(p.default) && <span className="text-soft"> ({prettyUnit(p.default.unit)})</span>}</span>
          <input className="field mt-1 font-read" inputMode={p.kind === 'text' ? 'text' : 'decimal'} value={texts[p.name] ?? ''} placeholder={String(isQuantity(p.default) ? p.default.value : p.default)} onChange={(e) => setTexts({ ...texts, [p.name]: e.target.value })} /></label>
      ))}</div>
      {drawn && sketch && <p className="mt-2 text-soft">{sketch.spin ? 'Width is that of your drawing, which is half of the part. Inner radius is the way from the middle to the drawing.' : OWN_KINDS.svg.hint.replace(/^Dark.*?holes\. /, '')}</p>}
      {own && fileKind && <p className="mt-2 text-soft">{OWN_KINDS[fileKind].hint}</p>}
      {error && <p role="alert" className="mt-3 text-bad">{error}</p>}
      <button className="btn btn-main mt-4" disabled={busy || !g || bad || (own && !file) || (drawn && !sketch)}>{busy ? 'Making it…' : 'Add it'}</button>
    </form>
  )
}

const AXES = { X: new Vector3(1, 0, 0), Y: new Vector3(0, 1, 0), Z: new Vector3(0, 0, 1) }
const STEP = 1 // mm

/** Moves and turns one placed part, adds another one like it, or takes it away. */
export function PlacePart({ instance }: { instance: PartInstance }) {
  const projectId = useStudio((s) => s.projectId)
  const assembly = useStudio((s) => s.live.assembly)
  const taken = assembly?.instances
  const name = useStudio((s) => s.live.parts[instance.part_id]?.name) ?? instance.id
  const hollow = useStudio((s) => JSON.stringify(s.live.parts[instance.part_id]?.hollow ?? null))
  const { open } = useByHand()
  const [typed, setTyped] = useState<Record<string, string>>({})
  const [repeat, setRepeat] = useState(false)
  const [mirror, setMirror] = useState(false)
  const [putting, setPutting] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const at = useMemo(() => { const p = new Vector3().setFromMatrixPosition(plain(instance)); return [p.x, p.y, p.z] }, [instance])
  /** Where it is going. A second key press can come before the first move has arrived. */
  const here = { at, rotation: instance.transform.rotation }
  const goal = useRef(here)
  const latest = useRef(here)
  latest.current = here
  /** Moves on their way. While there are some, the arrival of an earlier one must not turn the goal back. */
  const onTheWay = useRef(0)
  useEffect(() => {
    if (!onTheWay.current) goal.current = latest.current
    // Only what has arrived is done. The user may already be typing in the next field.
    setTyped((old) => Object.fromEntries(Object.entries(old).filter(([i, text]) => Math.abs((number(text) ?? NaN) - at[Number(i)]!) >= 0.001 || number(text) === null)))
  }, [at, instance])
  if (!projectId) return null
  if (!open) return <Movement instance={instance} locked />
  const call = async (tool: string, args: object, label: string, back: Call[]) => {
    try { await api.callTool(projectId, tool, args); remember(label, back, [[tool, args]]); setError(null) } catch (e) { setError(errorText(e, 'That didn’t work.')); goal.current = latest.current }
  }
  const move = async (to: number[], rotation = goal.current.rotation) => {
    // Enter and then leaving the field ask for the same move.
    if (rotation === goal.current.rotation && to.every((v, i) => v === goal.current.at[i])) return
    goal.current = { at: to, rotation }
    onTheWay.current++
    return call('assembly_move_part', { instance_id: instance.id, transform: { translation: { value: to.map((v) => Math.round(v * 1000) / 1000), unit: 'mm' }, rotation } }, `Move ${name}`, [['assembly_move_part', { instance_id: instance.id, transform: instance.transform }]]).finally(() => { onTheWay.current-- })
  }
  const read = () => goal.current.at.map((v, i) => number(typed[i] ?? '') ?? v)
  const turn = (axis: Vector3) => {
    const [w, x, y, z] = goal.current.rotation as [number, number, number, number]
    const q = new Quaternion().setFromAxisAngle(axis, Math.PI / 2).multiply(new Quaternion(x, y, z, w)).normalize()
    const round = (v: number) => Math.round(v * 1e9) / 1e9
    void move(goal.current.at, [round(q.w), round(q.x), round(q.y), round(q.z)])
  }
  const again = () => {
    let id = instance.part_id
    for (let n = 2; taken?.some((i) => i.id === id); n++) id = `${instance.part_id}-${n}`
    void call('assembly_add_part', { id, part_id: instance.part_id, transform: { translation: { value: [at[0]! + 20, at[1]! + 20, at[2]!], unit: 'mm' }, rotation: instance.transform.rotation } }, `Add ${name}`, [['assembly_remove', { kind: 'instance', id }]]).then(() => useUi.getState().select({ kind: 'instance', id }))
  }
  return (
    <>
    <form aria-label="Place" className="mt-4 text-sm" onSubmit={(e) => { e.preventDefault(); void move(read()) }}>
      <h3 className="font-semibold">Place</h3>
      <div className="mt-1.5 grid grid-cols-3 gap-2">{(['X', 'Y', 'Z'] as const).map((axis, i) => (
        <label key={axis} className="text-soft">{axis} (mm)
          <input className="field mt-0.5 text-right font-read text-ink" inputMode="decimal" value={typed[i] ?? String(Math.round(at[i]! * 100) / 100)} onChange={(e) => setTyped({ ...typed, [i]: e.target.value })}
            onBlur={() => { if (typed[i] !== undefined && number(typed[i]!) !== null) void move(read()) }}
            onKeyDown={(e) => {
              if (e.key === 'Enter') { e.preventDefault(); if (typed[i] !== undefined && number(typed[i]!) !== null) void move(read()); return }
              const d = e.key === 'ArrowUp' ? 1 : e.key === 'ArrowDown' ? -1 : 0
              if (!d) return
              e.preventDefault()
              setTyped({})
              void move(read().map((v, k) => (k === i ? v + d * STEP * (e.shiftKey ? 10 : 1) : v)))
            }} /></label>
      ))}</div>
      <p className="mt-1.5 text-soft">Arrow keys move it by 1 mm, with Shift by 10.</p>
      <div className="mt-2 flex flex-wrap gap-1.5">{(['X', 'Y', 'Z'] as const).map((axis) => <button key={axis} type="button" className="btn" title={`A quarter turn around ${axis}`} onClick={() => turn(AXES[axis])}><Icon name="turn" />{axis}</button>)}</div>
      <div className="mt-2 flex flex-wrap gap-1.5"><button type="button" className="btn" onClick={again}>Another one</button>
        <button type="button" className={`btn ${repeat ? 'btn-on' : ''}`} aria-expanded={repeat} onClick={() => { setMirror(false); setPutting(false); setRepeat(!repeat) }}>Repeat…</button>
        <button type="button" className={`btn ${mirror ? 'btn-on' : ''}`} aria-expanded={mirror} onClick={() => { setRepeat(false); setPutting(false); setMirror(!mirror) }}>Mirror…</button>
        {taken!.length > 1 && <button type="button" className={`btn ${putting ? 'btn-on' : ''}`} aria-expanded={putting} onClick={() => { setRepeat(false); setMirror(false); setPutting(!putting) }}>Put it on…</button>}
        <button type="button" className="btn" onClick={() => { void call('assembly_remove', { kind: 'instance', id: instance.id }, `Remove ${name}`, putBack(assembly!, instance)).then(() => useUi.getState().select(null)) }}><Icon name="bin" />Remove</button></div>
      {error && <p role="alert" className="mt-2 text-bad">{error}</p>}
    </form>
    {repeat && <Repeat key={instance.id} instance={instance} at={at} name={name} done={() => setRepeat(false)} />}
    {putting && <PutOn key={instance.id} instance={instance} go={(by) => move(at.map((v, i) => v + by[i]!)).then(() => setPutting(false))} />}
    {mirror && <Mirror key={instance.id} instance={instance} name={name} done={() => setMirror(false)} />}
    <Movement instance={instance} />
    <Edges partId={instance.part_id} />
    <HollowOut key={instance.part_id + hollow} partId={instance.part_id} />
    <Combine instance={instance} />
    </>
  )
}

/** A row, a grid or a circle of the same part. */
function Repeat({ instance, at, name, done }: { instance: PartInstance; at: number[]; name: string; done: () => void }) {
  const projectId = useStudio((s) => s.projectId)
  const [way, setWay] = useState<'row' | 'circle'>('row')
  const [t, setT] = useState<Record<string, string>>({ count: '4', x: '20', y: '0', z: '0', rows: '1', rx: '0', ry: '20', cx: '0', cy: '0', angle: '360' })
  const [axis, setAxis] = useState<'x' | 'y' | 'z'>('z')
  const [turns, setTurns] = useState(true)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const n = (key: string) => number(t[key] ?? '') ?? NaN
  const mm = (value: number[]) => ({ value, unit: 'mm' })
  const field = (key: string, label: string, wide = false) => <label key={key} className={`text-soft ${wide ? 'col-span-3 flex items-center justify-between gap-2' : ''}`}>{label}<input className={`field text-right font-read text-ink ${wide ? 'w-20 py-0.5' : 'mt-0.5'}`} inputMode="decimal" value={t[key]} onChange={(e) => setT({ ...t, [key]: e.target.value })} /></label>
  // The two directions in which the circle lies. Its centre has the height of the part.
  const [a, b] = { x: [1, 2], y: [2, 0], z: [0, 1] }[axis] as [number, number]
  const used = way === 'row' ? ['count', 'x', 'y', 'z', 'rows', ...(n('rows') > 1 ? ['rx', 'ry'] : [])] : ['count', 'cx', 'cy', 'angle']
  const start = async () => {
    const centre = [...at]
    centre[a] = n('cx')
    centre[b] = n('cy')
    const args = { instance_id: instance.id, ...(way === 'row'
      ? { row: { count: n('count'), step: mm([n('x'), n('y'), n('z')]) }, ...(n('rows') > 1 ? { rows: { count: n('rows'), step: mm([n('rx'), n('ry'), 0]) } } : {}) }
      : { circle: { count: n('count'), centre: mm(centre), axis, angle: { value: n('angle'), unit: 'deg' }, turn: turns } }) }
    setBusy(true)
    try {
      const made = (await api.callTool(projectId!, 'assembly_repeat_part', args)) as { instances: string[] }
      remember(`Repeat ${name}`, made.instances.map((id): Call => ['assembly_remove', { kind: 'instance', id }]), [['assembly_repeat_part', args]])
      done()
    } catch (e) { setError(errorText(e, 'That didn’t work.')); setBusy(false) }
  }
  return (
    <form aria-label="Repeat" className="mt-3 rounded border border-edge2 bg-raised p-2.5 text-sm" onSubmit={(e) => { e.preventDefault(); void start() }}>
      <div role="radiogroup" aria-label="Arrangement" className="flex gap-4">{([['row', 'In a row'], ['circle', 'In a circle']] as const).map(([id, label]) => <label key={id} className="flex items-center gap-1.5"><input type="radio" className="accent-beam" checked={way === id} onChange={() => { setWay(id); setError(null) }} />{label}</label>)}</div>
      <div className="mt-2 grid grid-cols-3 gap-2">
        {field('count', 'How many, with this one', true)}
        {way === 'row' ? <>
          <p className="col-span-3">From one to the next (mm)</p>{field('x', 'X')}{field('y', 'Y')}{field('z', 'Z')}
          {field('rows', 'How many rows', true)}
          {n('rows') > 1 && <><p className="col-span-3">From row to row (mm)</p>{field('rx', 'X')}{field('ry', 'Y')}</>}
        </> : <>
          <p className="col-span-3">The middle of the circle (mm)</p>{field('cx', 'XYZ'[a]!)}{field('cy', 'XYZ'[b]!)}
          <label className="text-soft">Around<select className="field mt-0.5 text-ink" value={axis} onChange={(e) => setAxis(e.target.value as typeof axis)}>{(['x', 'y', 'z'] as const).map((v) => <option key={v} value={v}>{v.toUpperCase()}</option>)}</select></label>
          {field('angle', 'Angle (degrees)', true)}
          <label className="col-span-3 flex items-center gap-2"><input type="checkbox" className="accent-beam" checked={turns} onChange={(e) => setTurns(e.target.checked)} />Turn them along, like spokes</label>
        </>}
      </div>
      <button className="btn btn-main mt-2.5" disabled={busy || used.some((k) => !Number.isFinite(n(k)))}>{busy ? 'Working…' : 'Place them'}</button>
      {error && <p role="alert" className="mt-2 text-bad">{error}</p>}
    </form>
  )
}

/** Puts a part against another one, so that nobody has to work out where that is. */
function PutOn({ instance, go }: { instance: PartInstance; go: (by: number[]) => Promise<void> }) {
  const assembly = useStudio((s) => s.live.assembly)!
  const parts = useStudio((s) => s.live.parts)
  const others = assembly.instances.filter((i) => i.id !== instance.id)
  const [on, setOn] = useState(others[0]?.id ?? '')
  const [where, setWhere] = useState<Where>('on top')
  const [gap, setGap] = useState('')
  const other = others.find((i) => i.id === on)
  const [mine, its] = [corners(parts[instance.part_id], instance), other ? corners(parts[other.part_id], other) : null]
  const room = gap.trim() ? number(gap) : 0
  const title = (i: PartInstance) => { const n = parts[i.part_id]?.name ?? i.id; return others.filter((x) => x.part_id === i.part_id).length > 1 ? `${n} (${i.id})` : n }
  return (
    <form aria-label="Put it on" className="mt-3 rounded border border-edge2 bg-raised p-2.5 text-sm" onSubmit={(e) => { e.preventDefault(); if (mine && its && room !== null) void go(besideMove(mine, its, where, room)) }}>
      <label className="block text-soft">Where<select className="field mt-0.5 text-ink" value={where} onChange={(e) => setWhere(e.target.value as Where)}>{Object.keys(WHERE).map((k) => <option key={k} value={k}>{k[0]!.toUpperCase() + k.slice(1)}</option>)}</select></label>
      <label className="mt-2 block text-soft">Of<select className="field mt-0.5 text-ink" value={on} onChange={(e) => setOn(e.target.value)}>{others.map((i) => <option key={i.id} value={i.id}>{title(i)}</option>)}</select></label>
      {where !== 'in the middle' && <label className="mt-2 flex items-center justify-between gap-2 text-soft">Room between them (mm)<input className="field w-16 py-0.5 text-right font-read text-ink" inputMode="decimal" placeholder="0" value={gap} onChange={(e) => setGap(e.target.value)} /></label>}
      <button className="btn btn-main mt-2.5" disabled={!mine || !its || room === null}>Move it there</button>
      {other && !its && <p className="mt-1.5 text-soft">The size of that part isn’t known.</p>}
    </form>
  )
}

const SIDES = { x: 'Left and right (X)', y: 'Front and back (Y)', z: 'Up and down (Z)' } as const

/** The mirror image of a part, on the other side. */
function Mirror({ instance, name, done }: { instance: PartInstance; name: string; done: () => void }) {
  const projectId = useStudio((s) => s.projectId)
  const [across, setAcross] = useState<keyof typeof SIDES>('x')
  const [at, setAt] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const start = async () => {
    const args = { instance_id: instance.id, across, ...(at.trim() ? { at: { value: number(at), unit: 'mm' } } : {}) }
    setBusy(true)
    try {
      const made = (await api.callTool(projectId!, 'assembly_mirror_part', args)) as { instance_id: string }
      remember(`Mirror ${name}`, [['assembly_remove', { kind: 'instance', id: made.instance_id }]], [['assembly_mirror_part', args]])
      done()
      useUi.getState().select({ kind: 'instance', id: made.instance_id })
    } catch (e) { setError(errorText(e, 'That didn’t work.')); setBusy(false) }
  }
  return (
    <form aria-label="Mirror" className="mt-3 rounded border border-edge2 bg-raised p-2.5 text-sm" onSubmit={(e) => { e.preventDefault(); void start() }}>
      <label className="block text-soft">Swap<select className="field mt-0.5 text-ink" value={across} onChange={(e) => setAcross(e.target.value as typeof across)}>{Object.entries(SIDES).map(([k, title]) => <option key={k} value={k}>{title}</option>)}</select></label>
      <label className="mt-2 flex items-center justify-between gap-2 text-soft">The mirror is at {across.toUpperCase()} (mm)<input className="field w-20 py-0.5 text-right font-read text-ink" inputMode="decimal" placeholder="usual" value={at} onChange={(e) => setAt(e.target.value)} /></label>
      <p className="mt-1.5 text-soft">Usually it stands at 0, or beside the part if that is there itself.</p>
      <button className="btn btn-main mt-2.5" disabled={busy || (!!at.trim() && number(at) === null)}>{busy ? 'Working…' : 'Place it'}</button>
      {error && <p role="alert" className="mt-2 text-bad">{error}</p>}
    </form>
  )
}

type Side = Hollow['open'][number]
const OPEN = { '+z': 'Top', '-z': 'Bottom', '-x': 'Left', '+x': 'Right', '-y': 'Front', '+y': 'Back' } as const

/** Leaves only the walls of a part. */
function HollowOut({ partId }: { partId: string }) {
  const projectId = useStudio((s) => s.projectId)
  const part = useStudio((s) => s.live.parts[partId])
  const now = part?.hollow ?? null
  const [wall, setWall] = useState(() => (now ? String(now.wall.value) : ''))
  const [open, setOpen] = useState<Side[]>(() => now?.open ?? ['+z'])
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  if (!part || part.component_id || part.piece) return null
  const mm = number(wall)
  const set = async (hollow: Hollow | null, label: string) => {
    setBusy(true)
    setError(null)
    const call = (h: Hollow | null): Call => ['cad_hollow_part', { part_id: partId, hollow: h }]
    try { await api.callTool(projectId!, ...call(hollow)); remember(label, [call(now)], [call(hollow)]) } catch (e) { setError(errorText(e, 'That didn’t work.')) }
    setBusy(false)
  }
  return (
    <form aria-label="Hollow" className="mt-4 text-sm" onSubmit={(e) => { e.preventDefault(); void set({ wall: { value: mm!, unit: 'mm' }, open }, 'Hollow out') }}>
      <h3 className="font-semibold">Hollow</h3>
      <label className="mt-1.5 flex items-center gap-2">Walls<input className="field w-16 text-right font-read text-ink" aria-label="Thickness of the walls" inputMode="decimal" placeholder="2" value={wall} disabled={busy} onChange={(e) => setWall(e.target.value)} />mm</label>
      <fieldset className="mt-1.5" disabled={busy}><legend className="text-soft">Open at the</legend>
        <div className="mt-0.5 grid grid-cols-3 gap-x-3 gap-y-0.5">{(Object.keys(OPEN) as Side[]).map((k) => <label key={k} className="flex items-center gap-1.5"><input type="checkbox" className="accent-beam" checked={open.includes(k)} onChange={(e) => setOpen(e.target.checked ? [...open, k] : open.filter((x) => x !== k))} />{OPEN[k]}</label>)}</div></fieldset>
      <div className="mt-2 flex gap-2"><button className="btn" disabled={busy || !mm || mm <= 0}>{busy ? 'Working…' : now ? 'Change' : 'Hollow it out'}</button>
        {now && <button type="button" className="btn" disabled={busy} onClick={() => void set(null, 'Fill it')}>Solid again</button>}</div>
      {error && <p role="alert" className="mt-2 text-bad">{error}</p>}
    </form>
  )
}

const WHICH = { all: 'All edges', top: 'Edges at the top', bottom: 'Edges at the bottom', upright: 'Upright edges' } as const

/** Rounds or bevels the edges of a part. */
function Edges({ partId }: { partId: string }) {
  const projectId = useStudio((s) => s.projectId)
  const part = useStudio((s) => s.live.parts[partId])
  const [which, setWhich] = useState<keyof typeof WHICH>('all')
  const [size, setSize] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  if (!part || part.component_id) return null
  const now = part.edges ?? []
  const mm = number(size)
  const set = async (edges: EdgeWork[], label: string) => {
    setBusy(true)
    setError(null)
    const call = (list: EdgeWork[]): Call => ['cad_work_edges', { part_id: partId, edges: list }]
    try { await api.callTool(projectId!, ...call(edges)); remember(label, [call(now)], [call(edges)]); setSize('') } catch (e) { setError(errorText(e, 'That didn’t work.')) }
    setBusy(false)
  }
  const work = (kind: EdgeWork['kind']) => set([...now.filter((e) => e.which !== which), { which, kind, size: { value: mm!, unit: 'mm' } }], kind === 'round' ? 'Round edges' : 'Bevel edges')
  return (
    <section aria-label="Edges" className="mt-4 text-sm">
      <h3 className="font-semibold">Edges</h3>
      {now.map((e) => <p key={e.which} className="mt-1.5 flex items-center gap-2"><span className="flex-1">{WHICH[e.which]}: {e.kind === 'round' ? 'rounded' : 'bevelled'}, {e.size.value} {e.size.unit}</span>
        <button type="button" className="btn" disabled={busy} aria-label={`Make sharp again: ${WHICH[e.which].toLowerCase()}`} onClick={() => void set(now.filter((x) => x !== e), 'Make edges sharp')}><Icon name="cross" /></button></p>)}
      <div className="mt-1.5 flex gap-2">
        <select className="field min-w-0 flex-1" aria-label="Which edges" value={which} disabled={busy} onChange={(e) => setWhich(e.target.value as keyof typeof WHICH)}>{Object.entries(WHICH).map(([k, title]) => <option key={k} value={k}>{title}</option>)}</select>
        <label className="flex items-center gap-1 text-soft"><input className="field w-16 text-right font-read text-ink" aria-label="Size of the edge" inputMode="decimal" placeholder="2" value={size} disabled={busy} onChange={(e) => { setSize(e.target.value); setError(null) }} />mm</label>
      </div>
      <div className="mt-2 flex gap-2">
        <button type="button" className="btn" disabled={busy || !mm || mm <= 0} onClick={() => void work('round')}>{busy ? 'Working…' : 'Round'}</button>
        <button type="button" className="btn" disabled={busy || !mm || mm <= 0} onClick={() => void work('bevel')}>Bevel</button>
      </div>
      {error && <p role="alert" className="mt-2 text-bad">{error}</p>}
    </section>
  )
}

const WAYS = { cut: 'Cut it out', join: 'Join them', overlap: 'Keep what they share' } as const

/** Makes one part out of the chosen one and another one, or takes such a part apart again. */
function Combine({ instance }: { instance: PartInstance }) {
  const projectId = useStudio((s) => s.projectId)
  const all = useStudio((s) => s.live.assembly?.instances) ?? []
  const parts = useStudio((s) => s.live.parts)
  const [other, setOther] = useState('')
  const [way, setWay] = useState<keyof typeof WAYS>('cut')
  const [keep, setKeep] = useState(false)
  const [gap, setGap] = useState('')
  const [every, setEvery] = useState(true)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const part = parts[instance.part_id]
  const others = all.filter((i) => i.id !== instance.id)
  const kind = others.find((i) => i.id === other)?.part_id
  const copies = others.filter((i) => i.part_id === kind).length - 1
  const room = gap.trim() ? number(gap) : 0
  const run = async (tool: string, args: object, label: string, back: (made: unknown) => Call[]) => {
    setBusy(true)
    setError(null)
    try { remember(label, back(await api.callTool(projectId!, tool, args)), [[tool, args]]); setOther('') } catch (e) { setError(errorText(e, 'That didn’t work.')) }
    setBusy(false)
  }
  const combine = () => {
    const args = { first: instance.id, second: other, way, ...(copies > 0 && every && way !== 'overlap' ? { copies: true } : {}), ...(way === 'cut' ? { keep, gap: { value: room, unit: 'mm' } } : {}) }
    void run('cad_combine_parts', args, WAYS[way], () => [['cad_take_apart', { instance_id: instance.id, second: other }]])
  }
  const apart = () => {
    const made = part!.combined!
    // The part gets its old id back, and then what was done to it since.
    const again = [...(part!.edges?.length ? [['cad_work_edges', { part_id: part!.id, edges: part!.edges }] as Call] : []), ...(part!.hollow ? [['cad_hollow_part', { part_id: part!.id, hollow: part!.hollow }] as Call] : []), ...(part!.holes ?? []).map((h) => drillAgain(part!, h.fastening)).filter((c) => c !== null)]
    void run('cad_take_apart', { instance_id: instance.id }, 'Take apart', (out) => [['cad_combine_parts', { first: instance.id, second: (out as { second: string | null }).second ?? all.find((i) => i.part_id === made.second)?.id, way: made.way, name: part!.name, ...(made.written ? { written: true } : {}), ...(made.also?.length ? { copies: (out as { also: string[] }).also } : {}), ...(made.way === 'cut' ? { keep: made.kept, gap: made.gap } : {}) }], ...again])
  }
  if (!others.length && !part?.combined) return null
  return (
    <section aria-label="Combine" className="mt-4 text-sm">
      <h3 className="font-semibold">Combine</h3>
      {part?.combined && <p className="mt-1.5"><button type="button" className="btn" disabled={busy} onClick={apart}>Take it apart</button> <span className="text-soft">{part.combined.also?.length ? `It’s made of one shape and ${part.combined.also.length + 1} of another.` : 'It’s made of two shapes.'}</span></p>}
      {others.length > 0 && <label className="mt-1.5 block text-soft">With
        <select className="field mt-0.5 text-ink" value={other} disabled={busy} onChange={(e) => { setOther(e.target.value); setError(null) }}>
          <option value="">Choose another part…</option>
          {others.map((i) => <option key={i.id} value={i.id}>{parts[i.part_id]?.name ?? i.id}{all.filter((x) => x.part_id === i.part_id).length > 1 ? ` (${i.id})` : ''}</option>)}
        </select></label>}
      {other && <>
        <div role="radiogroup" aria-label="How" className="mt-2 grid gap-1">{(Object.keys(WAYS) as (keyof typeof WAYS)[]).map((w) => <label key={w} className="flex items-center gap-2"><input type="radio" className="accent-beam" checked={way === w} onChange={() => setWay(w)} />{WAYS[w]}</label>)}</div>
        {copies > 0 && way !== 'overlap' && <label className="mt-2 flex items-center gap-2"><input type="checkbox" className="accent-beam" checked={every} onChange={(e) => setEvery(e.target.checked)} />{copies === 1 ? 'Also with the other one like it' : `Also with the other ${copies} like it`}</label>}
        {way === 'cut' && <div className="mt-2 grid gap-1.5">
          <label className="flex items-center gap-2"><input type="checkbox" className="accent-beam" checked={keep} onChange={(e) => setKeep(e.target.checked)} />Keep the other part, so that this is its pocket</label>
          <label className="flex items-center gap-2">Room around it (mm)<input className="field w-16 py-0.5 text-right font-read" inputMode="decimal" value={gap} placeholder="0" onChange={(e) => setGap(e.target.value)} /></label>
        </div>}
        <button type="button" className="btn btn-main mt-2.5" disabled={busy || room === null} onClick={combine}>{busy ? 'Working…' : WAYS[way]}</button>
      </>}
      {error && <p role="alert" className="mt-2 text-bad">{error}</p>}
    </section>
  )
}

/** The matrix in mm and Forge's own axes, whatever unit it was saved in. */
function plain(i: PartInstance): Matrix4 {
  const m = transformMatrix(i.transform) // metres, with y up
  const p = new Vector3().setFromMatrixPosition(m)
  return new Matrix4().makeTranslation(p.x * 1000, -p.z * 1000, p.y * 1000)
}
