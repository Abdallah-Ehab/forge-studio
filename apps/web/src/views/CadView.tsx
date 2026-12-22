import { useCallback, useMemo, useRef, useState } from 'react'
import { Box3, Matrix4, Plane, Vector3, type Group } from 'three'
import { Dimensions, Instances, SceneLabel, Stage3D, type Tone } from '@/components/Scene3D'
import { Empty, Icon, Segmented } from '@/components/ui'
import { assemblyBounds, explodeOffsets, partBox, transformMatrix } from '@/lib/kinematics'
import { humanize } from '@/lib/labels'
import { fmtQuantity, sig } from '@/lib/units'
import { useStudio } from '@/state/studio'
import { useUi } from '@/state/ui'
import type { Assembly, Part } from '@/types/forge'

type Axis = 'off' | 'x' | 'y' | 'z'
/** Assembly axes (Z-up) in scene coordinates. */
const AXES = { x: new Vector3(1, 0, 0), y: new Vector3(0, 0, -1), z: new Vector3(0, 1, 0) }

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

export default function CadView() {
  const view = useStudio((s) => s.view)
  const selection = useUi((s) => s.selection)
  const [explode, setExplode] = useState(0)
  const [axis, setAxis] = useState<Axis>('off')
  const [cut, setCut] = useState(0.5)
  const [dims, setDims] = useState(false)
  const [fitKey, setFitKey] = useState(0)
  const groups = useRef(new Map<string, Group>())

  const assembly = useMemo(
    () => (view.assembly?.instances.length ? view.assembly : lineUp(view.partOrder, view.parts)),
    [view.assembly, view.partOrder, view.parts],
  )
  const bounds = useMemo(() => assemblyBounds(assembly, view.parts), [assembly, view.parts])
  const offsets = useMemo(() => explodeOffsets(assembly, view.parts), [assembly, view.parts])
  const homes = useMemo(() => new Map(assembly.instances.map((i) => [i.id, transformMatrix(i.transform)])), [assembly])
  const place = useCallback((id: string) => {
    const m = homes.get(id)?.clone() ?? new Matrix4()
    const o = offsets.get(id)
    return o && explode ? m.premultiply(new Matrix4().makeTranslation(o.clone().multiplyScalar(explode))) : m
  }, [homes, offsets, explode])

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
    for (const x of view.interference) { m.set(x.a, 'clash'); m.set(x.b, 'clash') }
    return m
  }, [selected, view.interference])

  const boxOf = (id: string): Box3 | null => {
    const i = assembly.instances.find((x) => x.id === id)
    return (i && partBox(view.parts[i.part_id])?.applyMatrix4(place(id))) ?? null
  }
  const dimBox = dims ? (selected ? boxOf(selected) : explode === 0 ? bounds : null) : null
  /** The part's name, plus the instance when the same part is used more than once. */
  const nameOf = (id: string) => {
    const part = assembly.instances.find((i) => i.id === id)?.part_id
    const name = view.parts[part ?? '']?.name ?? id
    return assembly.instances.filter((i) => i.part_id === part).length > 1 ? `${name} (${humanize(id).toLowerCase()})` : name
  }

  if (!view.partOrder.length) return <Empty title="No parts yet">Each part will appear here as the agent makes it, after you approve a mechanism.</Empty>
  return (
    <div className="flex h-full flex-col">
      <div className="flex flex-wrap items-center gap-x-6 gap-y-2 border-b border-edge bg-panel px-3 py-1.5 text-sm text-soft">
        <label className="flex items-center gap-2">Spread apart
          <input type="range" min={0} max={1} step={0.01} value={explode} onChange={(e) => setExplode(Number(e.target.value))} className="w-28 accent-ink" />
        </label>
        <div className="flex items-center gap-2">Cut through
          <Segmented label="Cut through" value={axis} onChange={setAxis} options={[{ value: 'off', label: 'Off' }, { value: 'x', label: 'X' }, { value: 'y', label: 'Y' }, { value: 'z', label: 'Z' }]} />
          {axis !== 'off' && <>
            <input type="range" aria-label="Cut position" min={0} max={1} step={0.005} value={cut} onChange={(e) => setCut(Number(e.target.value))} className="w-28 accent-ink" />
            <span className="w-20 font-read text-xs">{sig(cutAt * 1000, 3)} mm</span>
          </>}
        </div>
        <button className={`btn ${dims ? 'btn-on' : ''}`} aria-pressed={dims} onClick={() => setDims(!dims)}>Dimensions</button>
        <button className="btn ml-auto" onClick={() => setFitKey(fitKey + 1)}><Icon name="fit" />Fit</button>
      </div>
      <div className="relative min-h-0 flex-1" data-testid="cad-scene" data-instances={assembly.instances.length}>
        <Stage3D bounds={bounds} fitKey={fitKey} onMiss={() => useUi.getState().select(null)} label="3D model of the assembly">
          <Instances instances={assembly.instances} parts={view.parts} versions={view.partVersion} groups={groups} tones={tones} clip={clip}
            fresh={view.fresh} place={place} onPick={(id) => useUi.getState().select({ kind: 'instance', id })} />
          {dimBox && <Dimensions box={dimBox} />}
          {view.interference.map((x) => {
            const a = boxOf(x.a)
            const b = boxOf(x.b)
            if (!a || !b) return null
            const both = a.clone().intersect(b)
            return <SceneLabel key={`${x.a}-${x.b}`} tone="bad" at={(both.isEmpty() ? a : both).getCenter(new Vector3())} text={`Overlap${x.volume ? ` ${fmtQuantity(x.volume)}` : ''}`} />
          })}
        </Stage3D>
        <ul aria-label="Parts" className="absolute top-3 left-3 max-h-[70%] overflow-y-auto text-sm">
          {assembly.instances.map((i) => (
            <li key={i.id}><button onClick={() => useUi.getState().select({ kind: 'instance', id: i.id })}
              className={`flex items-center gap-1.5 rounded px-1.5 py-0.5 text-left ${selected === i.id ? 'bg-ink text-screen' : 'text-soft hover:text-ink'}`}>
              {tones.get(i.id) === 'clash' && <Icon name="warn" size={13} className="text-bad" />}{nameOf(i.id)}
            </button></li>
          ))}
        </ul>
        {view.interference.length > 0 && (
          <div role="status" className="absolute bottom-3 left-3 rounded border border-bad bg-panel px-3 py-2 text-sm">
            {view.interference.map((x) => <p key={`${x.a}-${x.b}`}>{nameOf(x.a)} and {nameOf(x.b).toLowerCase()} overlap{x.volume && <> by {fmtQuantity(x.volume)}</>}</p>)}
          </div>
        )}
      </div>
    </div>
  )
}
