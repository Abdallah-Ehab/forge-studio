import { useMemo, useRef, useState } from 'react'
import { errorText } from '@/lib/api'
import { humanize } from '@/lib/labels'
import { prettyUnit } from '@/lib/units'
import { api } from '@/state/studio'
import type { Quantity } from '@/types/forge'
import type { LibraryPart } from './BenchParts'
import { Icon } from './ui'

const isQuantity = (v: unknown): v is Quantity => typeof v === 'object' && v !== null && 'unit' in v
const number = (text: string): number | null => {
  const n = Number(text.trim().replace(',', '.'))
  return text.trim() && Number.isFinite(n) ? n : null
}
const KINDS = { power_in: 'Supply (+)', ground: 'Ground', bidirectional: 'Signal', input: 'Input', output: 'Output' } as const
const CATEGORIES = { sensor: 'Sensor', driver: 'Driver', display: 'Display', power: 'Supply or regulator', switch: 'Switch', connector: 'Connector' } as const

/** Adds a part that the library lacks: like another one with other numbers, or a module of which only the pins are known. */
export function OwnPart({ projectId, parts, onClose, onSaved }: { projectId: string; parts: LibraryPart[]; onClose: () => void; onSaved: (id: string) => void }) {
  const [way, setWay] = useState<'like' | 'module'>('like')
  const [name, setName] = useState('')
  const [source, setSource] = useState('')
  const choices = useMemo(() => parts.filter((p) => !['mcu', 'connector'].includes(p.category)).sort((a, b) => a.name.localeCompare(b.name)), [parts])
  const [base, setBase] = useState('')
  const [texts, setTexts] = useState<Record<string, string>>({})
  const like = choices.find((p) => p.id === base)
  const numbers = Object.entries(like?.params ?? {}).filter((e): e is [string, Quantity | number] => isQuantity(e[1]) || typeof e[1] === 'number')
  const [category, setCategory] = useState<keyof typeof CATEGORIES>('sensor')
  const [pins, setPins] = useState<{ id: string; kind: keyof typeof KINDS }[]>([{ id: 'VCC', kind: 'power_in' }, { id: 'GND', kind: 'ground' }, { id: 'OUT', kind: 'bidirectional' }])
  const [supply, setSupply] = useState({ min: '3.3', max: '5', current: '10' })
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const opened = useRef(false)
  const changed = numbers.filter(([k]) => texts[k]?.trim())
  const ready = name.trim() && (way === 'like' ? like && changed.every(([k]) => number(texts[k]!) !== null)
    : pins.length > 1 && pins.every((p) => p.id.trim() && !/\s/.test(p.id.trim())) && [supply.min, supply.max, supply.current].every((v) => number(v) !== null))
  const save = async () => {
    setBusy(true)
    setError(null)
    const given = way === 'like'
      ? { like: base, params: Object.fromEntries(changed.map(([k, v]) => [k, isQuantity(v) ? { value: number(texts[k]!), unit: v.unit } : number(texts[k]!)])) }
      : { module: { category, pins: pins.map((p) => ({ id: p.id.trim(), kind: p.kind })), supply_voltage_min: { value: number(supply.min), unit: 'V' }, supply_voltage_max: { value: number(supply.max), unit: 'V' }, supply_current: { value: number(supply.current), unit: 'mA' } } }
    try {
      const out = (await api.callTool(projectId, 'parts_save_own', { name: name.trim(), sources: source.trim() ? [source.trim()] : ['entered by the user'], ...given })) as { part: { id: string } }
      onSaved(out.part.id)
    } catch (e) { setError(errorText(e, 'The part wasn’t saved.')); setBusy(false) }
  }
  return (
    <dialog ref={(d) => { if (d && !opened.current) { opened.current = true; d.showModal() } }} onClose={onClose} aria-labelledby="own-part" className="m-auto max-h-[90vh] w-full max-w-lg overflow-y-auto rounded border border-edge2 bg-panel p-5 text-ink backdrop:bg-black/60">
      <form className="text-sm" onSubmit={(e) => { e.preventDefault(); void save() }}>
        <h2 id="own-part" className="text-lg font-semibold">Add your own part</h2>
        <p className="mt-1 text-soft">It’s saved in your settings, for all your projects.</p>
        <label className="mt-3 block">Name<input className="field mt-1" value={name} maxLength={60} placeholder="Blue LED from the drawer" onChange={(e) => setName(e.target.value)} /></label>
        <fieldset className="mt-3 grid gap-1.5"><legend className="mb-1">What is it?</legend>
          <label className="flex gap-2"><input type="radio" name="way" checked={way === 'like'} onChange={() => setWay('like')} />Like a part that Forge knows, with other numbers</label>
          <label className="flex gap-2"><input type="radio" name="way" checked={way === 'module'} onChange={() => setWay('module')} />Something else, such as a sensor board</label></fieldset>
        {way === 'like' ? (
          <>
            <label className="mt-3 block">It works like
              <select className="field mt-1" value={base} onChange={(e) => { setBase(e.target.value); setTexts({}) }}><option value="">Choose a part…</option>{choices.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}</select></label>
            {like && <p className="mt-2 text-soft">Fill in only what is different.</p>}
            <div className="mt-1 grid grid-cols-2 gap-x-4 gap-y-2">{numbers.map(([k, v]) => (
              <label key={k} className="flex flex-col justify-end">{humanize(k)}{isQuantity(v) && <span className="text-soft"> ({prettyUnit(v.unit)})</span>}
                <input className="field mt-1 font-read" inputMode="decimal" value={texts[k] ?? ''} placeholder={String(isQuantity(v) ? v.value : v)} onChange={(e) => setTexts({ ...texts, [k]: e.target.value })} /></label>
            ))}</div>
          </>
        ) : (
          <>
            <label className="mt-3 block">Kind<select className="field mt-1" value={category} onChange={(e) => setCategory(e.target.value as keyof typeof CATEGORIES)}>{Object.entries(CATEGORIES).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</select></label>
            <p className="mt-3">Pins, in the order in which they lie on the part</p>
            <ul className="mt-1 grid gap-1.5">{pins.map((p, n) => (
              <li key={n} className="flex gap-2">
                <input className="field" aria-label={`Name of pin ${n + 1}`} value={p.id} onChange={(e) => setPins(pins.map((x, i) => (i === n ? { ...x, id: e.target.value } : x)))} />
                <select className="field" aria-label={`What pin ${n + 1} is`} value={p.kind} onChange={(e) => setPins(pins.map((x, i) => (i === n ? { ...x, kind: e.target.value as keyof typeof KINDS } : x)))}>{Object.entries(KINDS).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</select>
                <button type="button" className="btn" aria-label={`Remove pin ${n + 1}`} disabled={pins.length < 3} onClick={() => setPins(pins.filter((_, i) => i !== n))}><Icon name="cross" /></button>
              </li>
            ))}</ul>
            <button type="button" className="btn mt-1.5" onClick={() => setPins([...pins, { id: '', kind: 'bidirectional' }])}>Add a pin</button>
            <div className="mt-3 grid grid-cols-3 gap-3">
              {([['min', 'Lowest supply', 'V'], ['max', 'Highest supply', 'V'], ['current', 'It draws at most', 'mA']] as const).map(([k, label, unit]) => (
                <label key={k}>{label} <span className="text-soft">({unit})</span><input className="field mt-1 font-read" inputMode="decimal" value={supply[k]} onChange={(e) => setSupply({ ...supply, [k]: e.target.value })} /></label>
              ))}
            </div>
            <p className="mt-2 text-soft">Forge simulates only the current it draws. It doesn’t know what its other pins do.</p>
          </>
        )}
        <label className="mt-3 block">Where do the numbers come from?<input className="field mt-1" value={source} placeholder="A link to the datasheet, or “measured”" onChange={(e) => setSource(e.target.value)} /></label>
        {error && <p role="alert" className="mt-3 text-bad">{error}</p>}
        <div className="mt-4 flex gap-2"><button className="btn btn-main" disabled={busy || !ready}><Icon name="check" />Save and add</button><button type="button" className="btn" onClick={onClose}>Cancel</button></div>
      </form>
    </dialog>
  )
}
