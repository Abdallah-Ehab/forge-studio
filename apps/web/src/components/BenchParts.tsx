import { useCallback, useEffect, useMemo, useState } from 'react'
import { parseValue, type Operation } from '@/lib/bench'
import { symbolKind } from '@/lib/graph'
import { fmtScalar } from '@/lib/units'
import { api } from '@/state/studio'
import type { Circuit, ComponentInstance, Params } from '@/types/forge'
import { PART_MIME } from './SchematicSurface'
import { OwnPart } from './OwnPart'
import { PartInfo } from './PartInfo'
import { Icon } from './ui'

export interface LibraryPart { id: string; category: string; name: string; description: string; words?: string; params: Params; can_simulate: boolean; own: boolean }

const GROUPS: [string, string][] = [
  ['power', 'Batteries, supplies and regulators'], ['passive', 'Resistors, capacitors, coils'], ['semiconductor', 'LEDs, diodes, transistors'], ['display', 'Displays and sound'],
  ['switch', 'Switches, buttons and relays'], ['motor', 'Motors'], ['driver', 'Motor drivers'], ['mcu', 'Microcontrollers'], ['sensor', 'Sensors'], ['connector', 'Connectors'],
]

/** Every part that can go in a circuit, or null while loading. */
export function usePartList(projectId: string): { parts: LibraryPart[] | null; reload: () => void } {
  const [asked, setAsked] = useState(0)
  const [parts, setParts] = useState<LibraryPart[] | null>(null)
  useEffect(() => {
    let gone = false
    api.callTool(projectId, 'bench_parts', {}).then(
      (r) => { if (!gone) setParts((r as { parts: LibraryPart[] }).parts) },
      () => { if (!gone) setParts([]) })
    return () => { gone = true }
  }, [projectId, asked])
  return { parts, reload: useCallback(() => setAsked((n) => n + 1), []) }
}

/** Ground isn't a part but a mark on a pin, so it's placed differently. */
export const GROUND = 'ground'

export function BenchParts({ projectId, parts, onAdd, onChanged, placing }: { projectId: string; parts: LibraryPart[] | null; onAdd: (id: string) => void; onChanged: () => void; placing: boolean }) {
  const [adding, setAdding] = useState(false)
  const remove = (id: string) => void api.callTool(projectId, 'parts_remove_own', { part_id: id }).then(onChanged, () => undefined)
  const [search, setSearch] = useState('')
  const words = search.toLowerCase().split(/\s+/).filter(Boolean)
  const found = (parts ?? []).filter((p) => { const text = `${p.name} ${p.id} ${p.description} ${p.words ?? ''} ${p.category}`.toLowerCase(); return words.every((w) => text.includes(w)) })
  const ground = words.every((w) => 'ground gnd earth 0 v zero minus'.includes(w))
  return (
    <section className="grid gap-3 p-3 text-sm">
      <input className="field" type="search" aria-label="Find a part" placeholder="Find a part" value={search} onChange={(e) => setSearch(e.target.value)} />
      <p className="text-soft">Click a part to add it, or drag it onto the drawing. Then drag from one pin to another to connect them.</p>
      {!parts && <p className="text-soft">Loading the parts…</p>}
      {ground && (
        <button draggable aria-pressed={placing} title="0 V, the point that voltages are measured from" onClick={() => onAdd(GROUND)} onDragStart={(e) => { e.dataTransfer.setData(PART_MIME, GROUND); e.dataTransfer.effectAllowed = 'copy' }}
          className={`flex w-full cursor-grab items-center gap-2 rounded border px-2 py-1 text-left hover:border-dim ${placing ? 'chosen border-beam' : 'border-edge2 bg-raised'}`}>
          <Icon name="ground" />Ground<span className="ml-auto text-xs text-soft">{placing ? 'Now click a pin' : 'Goes on a pin'}</span>
        </button>
      )}
      {parts && !found.length && !ground && <p className="text-soft">No part matches. You can add your own below.</p>}
      {GROUPS.map(([category, title]) => {
        const list = found.filter((p) => p.category === category)
        return list.length > 0 && (
          <div key={category}>
            <h3 className="mb-1 font-semibold">{title}</h3>
            <ul className="grid gap-1">
              {list.map((p) => (
                <li key={p.id}>
                  <button draggable title={p.description} onClick={() => onAdd(p.id)} onDragStart={(e) => { e.dataTransfer.setData(PART_MIME, p.id); e.dataTransfer.effectAllowed = 'copy' }}
                    className="w-full cursor-grab rounded border border-edge2 bg-raised px-2 py-1 text-left hover:border-dim">
                    {p.name}{p.own && <span className="block text-xs text-soft">Your own part</span>}{!p.can_simulate && <span className="block text-xs text-soft">Can be drawn, but not simulated</span>}
                  </button>
                  {p.own && <button className="mt-0.5 text-xs text-soft underline underline-offset-3 hover:text-ink" aria-label={`Remove ${p.name} from your parts`} onClick={() => remove(p.id)}>Remove from my parts</button>}
                </li>
              ))}
            </ul>
          </div>
        )
      })}
      {parts && <button className="btn justify-self-start" onClick={() => setAdding(true)}>Add your own part…</button>}
      {adding && parts && <OwnPart projectId={projectId} parts={parts.filter((p) => !p.own)} onClose={() => setAdding(false)} onSaved={(id) => { setAdding(false); onChanged(); onAdd(id) }} />}
    </section>
  )
}

/** The selected part: its value, and its connections for those who don't want to drag. */
export function BenchPart({ projectId, c, circuit, library, edit }: { projectId: string; c: ComponentInstance; circuit: Circuit; library: LibraryPart[] | null; edit: (o: Operation) => void }) {
  const known = library?.find((p) => p.id === c.component_id)
  const kind = symbolKind(c)
  const value = c.value ?? known?.params.value ?? null
  const now = value === null ? '' : fmtScalar(value)
  const [text, setText] = useState<string | null>(null)
  const [bad, setBad] = useState(false)
  const netOf = useMemo(() => new Map<string, Circuit['nets'][number]>(circuit.nets.flatMap((n) => n.pins.map((p) => [`${p.ref}.${p.pin}`, n] as const))), [circuit])
  const all = useMemo(() => circuit.components.flatMap((o) => o.pins.map((p) => ({ id: `${o.ref}.${p.id}`, label: `${o.ref} ${p.name || p.id}` }))), [circuit])
  const save = () => {
    if (text === null || text === now) return
    const parsed = parseValue(text, kind)
    setBad(!parsed)
    if (parsed) edit({ op: 'set_value', ref: c.ref, value: parsed })
  }
  const pins = (
    <ul className="grid gap-1.5">
      {c.pins.map((p) => {
        const id = `${c.ref}.${p.id}`
        const net = netOf.get(id)
        return (
          <li key={p.id} className="flex items-center gap-1.5">
            <span className="w-1/4 shrink-0 [overflow-wrap:anywhere]">{p.name || p.id}</span>
            <select aria-label={`Connect ${id} to`} className="field min-w-0 flex-1 py-0.5" value="" onChange={(e) => { if (e.target.value) edit(e.target.value === GROUND ? { op: 'ground', pin: id } : { op: 'connect', a: id, b: e.target.value }) }}>
              <option value="">{net ? `on ${net.name}` : 'not connected'}</option>
              {net?.kind !== 'ground' && <option value={GROUND}>connect to ground</option>}
              {all.filter((o) => o.id !== id && (!net || netOf.get(o.id) !== net)).map((o) => <option key={o.id} value={o.id}>connect to {o.label}</option>)}
            </select>
            <button className="px-1 text-dim hover:text-ink disabled:invisible" disabled={!net || (net.pins.length < 2 && net.kind !== 'ground')} aria-label={`Disconnect ${id}`} title="Disconnect" onClick={() => net && edit({ op: 'cut', net: net.name, pins: [id] })}>×</button>
          </li>
        )
      })}
    </ul>
  )
  return (
    <section aria-label={`Selected part ${c.ref}`} className="grid gap-2 border-b border-edge p-3 text-sm">
      <h3><b className="font-semibold">{c.ref}</b> <span className="text-soft">{known?.name ?? c.component_id}</span></h3>
      {['resistor', 'capacitor', 'inductor'].includes(kind) && (
        <label className="flex items-center gap-2">Value
          <input className="field" value={text ?? now} aria-invalid={bad} onChange={(e) => { setText(e.target.value); setBad(false) }} onBlur={save} onKeyDown={(e) => { if (e.key === 'Enter') save() }} />
        </label>
      )}
      {bad && <p className="text-bad">Write it like {{ resistor: '220 or 4.7k', capacitor: '100n or 10 uF', inductor: '33u or 1 mH' }[kind as 'resistor' | 'capacitor' | 'inductor']}.</p>}
      {c.pins.length > 6 ? <details><summary>{c.pins.length} pins</summary><div className="mt-2">{pins}</div></details> : pins}
      <PartInfo projectId={projectId} id={c.component_id} />
    </section>
  )
}
