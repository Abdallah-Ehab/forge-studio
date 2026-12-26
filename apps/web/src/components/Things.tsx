import { useThree } from '@react-three/fiber'
import { useEffect, useRef, useState } from 'react'
import type { Group } from 'three'
import { Icon, Segmented } from '@/components/ui'
import type { RunFrames } from '@/lib/frames'
import { humanize } from '@/lib/labels'
import { firstPlace, freeId, MOST_THINGS, placeAt, sizeOf, THINGS_BACK, type Thing } from '@/lib/things'
import { toBase } from '@/lib/units'
import type { Playback } from '@/state/playback'

/** Loose things, where they stand at first or where the run has them now. */
export function ThingsScene({ things, table, frames, playback }: { things: Thing[]; table: number; frames: RunFrames | null; playback: Playback }) {
  return <>{things.map((t) => <Loose key={t.id} thing={t} table={table} frames={frames} playback={playback} />)}</>
}

function Loose({ thing, table, frames, playback }: { thing: Thing; table: number; frames: RunFrames | null; playback: Playback }) {
  const group = useRef<Group>(null)
  const invalidate = useThree((s) => s.invalidate)
  useEffect(() => {
    const put = (t: number) => {
      if (!group.current) return
      group.current.matrix.copy(placeAt(frames, thing.id, t) ?? firstPlace(thing, table))
      group.current.matrixWorldNeedsUpdate = true
      invalidate()
    }
    put(playback.t)
    return frames ? playback.onTick(put) : undefined
  }, [thing, table, frames, playback, invalidate])
  const { wide, deep, high } = sizeOf(thing)
  return (
    <group ref={group} matrixAutoUpdate={false}>
      <mesh castShadow raycast={() => null}>
        {thing.shape === 'box' ? <boxGeometry args={[wide, high, deep]} /> : thing.shape === 'ball' ? <sphereGeometry args={[wide / 2, 32, 20]} /> : <cylinderGeometry args={[wide / 2, wide / 2, high, 40]} />}
        <meshStandardMaterial color="#e08a3c" roughness={0.7} />
      </mesh>
    </group>
  )
}

type Quantity = Thing['width']
const mm = (q: Quantity | null) => (q ? String(Number((toBase(q) * 1000).toFixed(2))) : '')

/** The list of loose things, with a form to add and change them. */
export function ThingsPanel({ things, on, save, operate, beside }: {
  things: Thing[]; on: boolean
  /** Resolves to what went wrong, or null. */
  save: (things: Thing[]) => Promise<string | null>
  operate: (control: string, value: boolean) => void
  /** A free place next to the machine, in mm. */
  beside: number
}) {
  const [editing, setEditing] = useState<Thing | 'new' | null>(null)
  const [error, setError] = useState<string | null>(null)
  const run = async (next: Thing[]) => {
    const problem = await save(next)
    setError(problem)
    if (!problem) setEditing(null)
  }
  return (
    <section aria-label="Things on the table" className="grid gap-2 border-b border-edge p-3">
      <h3 className="font-semibold">Things on the table</h3>
      {!things.length && !editing && <p className="text-soft">Put a block, a ball or a can here, and see whether the machine can push or lift it.</p>}
      {!!things.length && <ul className="grid gap-1.5">
        {things.map((t) => (
          <li key={t.id} className="flex items-center gap-2" data-testid={`thing-${t.id}`}>
            <span className="min-w-0 flex-1"><b className="font-semibold">{humanize(t.id)}</b> <span className="text-soft">{Number((toBase(t.mass) * 1000).toFixed(1))} g</span></span>
            <button className="btn px-1.5 py-0.5" aria-label={`Change ${humanize(t.id)}`} onClick={() => { setError(null); setEditing(t) }}>Change</button>
            <button className="btn px-1.5 py-0.5" aria-label={`Remove ${humanize(t.id)}`} onClick={() => void run(things.filter((x) => x.id !== t.id))}><Icon name="cross" size={12} /></button>
          </li>
        ))}
      </ul>}
      {editing ? <ThingForm key={editing === 'new' ? 'new' : editing.id} old={editing === 'new' ? null : editing} things={things} beside={beside} cancel={() => { setError(null); setEditing(null) }}
        save={(t) => void run(editing === 'new' ? [...things, t] : things.map((x) => (x.id === t.id ? t : x)))} />
        : <div className="flex flex-wrap gap-1.5">
          {things.length < MOST_THINGS && <button className="btn" title={on ? 'This stops the machine' : undefined} onClick={() => { setError(null); setEditing('new') }}>Add a thing…</button>}
          {on && !!things.length && <button className="btn" onClick={() => operate(THINGS_BACK, true)}>Put them back</button>}
        </div>}
      {error && <p role="alert" className="text-bad">{error}</p>}
    </section>
  )
}

function ThingForm({ old, things, beside, save, cancel }: { old: Thing | null; things: Thing[]; beside: number; save: (t: Thing) => void; cancel: () => void }) {
  const [shape, setShape] = useState<Thing['shape']>(old?.shape ?? 'box')
  const [text, setText] = useState({
    width: mm(old?.width ?? null) || '20', depth: mm(old?.depth ?? old?.width ?? null) || '20', height: mm(old?.height ?? old?.width ?? null) || '20',
    mass: old ? String(Number((toBase(old.mass) * 1000).toFixed(2))) : '10', x: old ? mm(old.x) : String(beside), y: old ? mm(old.y) : '0', grip: String(old?.grip ?? 0.5),
  })
  const number = (key: keyof typeof text) => { const v = text[key].trim().replace(',', '.'); return v && Number.isFinite(Number(v)) ? Number(v) : null }
  const field = (key: keyof typeof text, label: string, unit: string) => (
    <label className="flex items-center justify-between gap-2"><span className="text-soft">{label}</span>
      <span className="flex items-center gap-1.5"><input className="field w-20 py-1" inputMode="decimal" value={text[key]} onChange={(e) => setText({ ...text, [key]: e.target.value })} /><span className="w-6">{unit}</span></span></label>
  )
  const ready = Object.keys(text).every((k) => number(k as keyof typeof text) !== null)
  const q = (key: keyof typeof text, unit = 'mm') => ({ value: number(key)!, unit })
  return (
    <form aria-label={old ? 'Change the thing' : 'New thing'} className="grid gap-2 rounded border border-edge2 p-2" onSubmit={(e) => {
      e.preventDefault()
      if (!ready) return
      save({
        id: old?.id ?? freeId(shape, things), shape, width: q('width'), depth: shape === 'box' ? q('depth') : null, height: shape === 'ball' ? null : q('height'),
        mass: q('mass', 'g'), x: q('x'), y: q('y'), above: old?.above ?? { value: 0, unit: 'mm' }, turned: old?.turned ?? { value: 0, unit: 'deg' }, grip: number('grip')!,
      })
    }}>
      <Segmented label="Shape" value={shape} onChange={setShape} options={[{ value: 'box', label: 'Block' }, { value: 'ball', label: 'Ball' }, { value: 'can', label: 'Can' }]} />
      {field('width', shape === 'box' ? 'Width (x)' : 'Diameter', 'mm')}
      {shape === 'box' && field('depth', 'Depth (y)', 'mm')}
      {shape !== 'ball' && field('height', 'Height', 'mm')}
      {field('mass', 'Weight', 'g')}
      {field('x', 'Place x', 'mm')}
      {field('y', 'Place y', 'mm')}
      {field('grip', 'Friction', '')}
      <p className="text-soft">Friction: about 0.3 for smooth plastic, 0.5 for wood and 1 for rubber.</p>
      <div className="flex gap-1.5"><button className="btn btn-main" disabled={!ready}>Save</button><button type="button" className="btn" onClick={cancel}>Cancel</button></div>
    </form>
  )
}
