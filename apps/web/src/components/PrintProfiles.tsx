import { useRef, useState } from 'react'
import { errorText } from '@/lib/api'
import { profileId, type PrintProfiles as Profiles } from '@/lib/print'
import { api, useStudio } from '@/state/studio'
import type { MaterialProfile, PrinterProfile, PrintPlan, Quantity } from '@/types/forge'
import { Icon, Reading } from './ui'

type Kind = 'printer' | 'material'
interface Field { key: string; label: string; unit: string; hint?: string; optional?: boolean }
const FIELDS: Record<Kind, Field[]> = {
  printer: [
    { key: 'bed_x', label: 'Bed width (X)', unit: 'mm', hint: 'For a round bed, the largest rectangle that fits in it' },
    { key: 'bed_y', label: 'Bed depth (Y)', unit: 'mm' },
    { key: 'height', label: 'Tallest print (Z)', unit: 'mm' },
    { key: 'nozzle', label: 'Nozzle', unit: 'mm' },
    { key: 'layer_height', label: 'Layer height', unit: 'mm' },
  ],
  material: [
    { key: 'min_wall', label: 'Thinnest wall', unit: 'mm' },
    { key: 'clearance', label: 'Gap between moving parts', unit: 'mm' },
    { key: 'density', label: 'Density', unit: 'g/cm^3' },
    { key: 'max_overhang', label: 'Steepest overhang without support', unit: 'deg', hint: '0° is a vertical wall, 90° a flat ceiling' },
    { key: 'shrinkage', label: 'Shrinkage', unit: '%', hint: 'Leave empty if you don’t know it', optional: true },
    { key: 'yield_strain', label: 'Stretch before it stays bent', unit: '%', hint: 'For snap-fits: “elongation at yield” in the data sheet. Leave empty if you don’t know it', optional: true },
  ],
}
const TITLE: Record<Kind, string> = { printer: 'Printer', material: 'Material' }
type Profile = PrinterProfile | MaterialProfile
const value = (p: Profile, key: string) => (p as unknown as Record<string, Quantity | null>)[key]

/** Which printer and material the project uses. Nothing is chosen until the user or the agent does it. */
export function PrintProfiles({ plan, profiles, outdated, onProfiles }: { plan: PrintPlan; profiles: Profiles; outdated: string[]; onProfiles: (p: Profiles) => void }) {
  return (
    <section aria-label="Printer and material" className="grid gap-x-8 gap-y-4 @3xl:grid-cols-2">
      <Choice kind="printer" chosen={plan.printer} list={profiles.printers} by={plan.chosen_by} outdated={outdated} onProfiles={onProfiles} />
      <Choice kind="material" chosen={plan.material} list={profiles.materials} by={plan.chosen_by} outdated={outdated} onProfiles={onProfiles} />
    </section>
  )
}

function Choice({ kind, chosen, list, by, outdated, onProfiles }: {
  kind: Kind; chosen: Profile | null; list: Profile[]; by: PrintPlan['chosen_by']; outdated: string[]; onProfiles: (p: Profiles) => void
}) {
  const projectId = useStudio((s) => s.projectId)
  const [error, setError] = useState<string | null>(null)
  const [adding, setAdding] = useState<Profile | 'new' | null>(null)
  const choose = async (id: string) => {
    if (!id) return
    try { await api.callTool(projectId!, 'print_choose_profiles', { [`${kind}_id`]: id }); setError(null) }
    catch (e) { setError(errorText(e, `The ${kind} wasn’t saved.`)) }
  }
  const remove = async (id: string) => {
    try { onProfiles((await api.callTool(projectId!, 'print_remove_profile', { kind, id })) as Profiles); setError(null) }
    catch (e) { setError(errorText(e, `The ${kind} wasn’t removed.`)) }
  }
  const known = list.find((p) => p.id === chosen?.id)
  const stretch = chosen && 'yield_strain_source' in chosen ? chosen.yield_strain_source : ''
  const sources = [...new Set([...(chosen?.sources ?? []), ...(stretch ? [stretch] : [])])]
  return (
    <div>
      <div className="flex items-end gap-2">
        <label className="flex-1 text-sm">{TITLE[kind]}
          <select className={`field mt-1 ${chosen ? '' : 'border-live'}`} value={chosen?.id ?? ''} onChange={(e) => void choose(e.target.value)}>
            {!chosen && <option value="">Choose your {kind}…</option>}
            {chosen && !known && <option value={chosen.id}>{chosen.name}</option>}
            {(['custom', 'preset'] as const).map((origin) => {
              const some = list.filter((p) => p.origin === origin)
              return some.length > 0 && <optgroup key={origin} label={origin === 'custom' ? 'Your own' : 'Presets'}>{some.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}</optgroup>
            })}
          </select>
        </label>
        <button className="btn min-h-9" onClick={() => setAdding('new')}>Add {kind}…</button>
      </div>
      {error && <p role="alert" className="mt-1.5 text-sm text-bad">{error}</p>}
      {chosen && outdated.includes(chosen.id) && (
        <p className="mt-1.5 text-sm text-warn">This {kind} has changed in your settings. <button className="underline underline-offset-3" onClick={() => void choose(chosen.id)}>Use the new numbers</button></p>
      )}
      {chosen && (
        <details className="mt-1.5 text-sm">
          <summary className="text-soft">{by === 'agent' ? 'Chosen by the agent. ' : ''}{chosen.unverified.length ? `Numbers, ${chosen.unverified.length} unverified` : 'Numbers and where they come from'}</summary>
          <table className="mt-1 w-full"><tbody>
            {FIELDS[kind].map((f) => (
              <tr key={f.key} className="border-b border-edge">
                <th scope="row" className="py-1 text-left font-normal text-soft">{f.label}</th>
                <td className="py-1 text-right">{value(chosen, f.key) ? <Reading v={value(chosen, f.key)} /> : <span className="text-dim">Not known</span>}{chosen.unverified.includes(f.key) && <span className="ml-2 text-warn">unverified</span>}</td>
              </tr>
            ))}
          </tbody></table>
          {chosen.note && <p className="mt-1.5 text-soft">{chosen.note}</p>}
          <p className="mt-1.5 text-soft">{sources.length ? 'Source: ' : 'No source.'}
            {sources.map((s, i) => <span key={s}>{i > 0 && ', '}{/^https?:\/\//.test(s) ? <a className="underline underline-offset-3 hover:text-ink" href={s} target="_blank" rel="noreferrer">{new URL(s).hostname}</a> : s}</span>)}
          </p>
          <div className="mt-2 flex gap-2">
            <button className="btn" onClick={() => setAdding(chosen)}>{known?.origin === 'custom' ? 'Change…' : 'Copy and change…'}</button>
            {known?.origin === 'custom' && <button className="btn" onClick={() => void remove(chosen.id)}>Remove from my list</button>}
          </div>
        </details>
      )}
      {adding && <ProfileForm kind={kind} from={adding === 'new' ? null : adding} own={adding !== 'new' && known?.origin === 'custom'} taken={list.map((p) => p.id)}
        onClose={() => setAdding(null)} onSaved={(p, id) => { onProfiles(p); void choose(id) }} />}
    </div>
  )
}

const number = (text: string): number | null => {
  const n = Number(text.trim().replace(',', '.'))
  return text.trim() && Number.isFinite(n) ? n : null
}

function ProfileForm({ kind, from, own, taken, onClose, onSaved }: {
  kind: Kind; from: Profile | null; own: boolean; taken: string[]; onClose: () => void; onSaved: (p: Profiles, id: string) => void
}) {
  const projectId = useStudio((s) => s.projectId)
  const [name, setName] = useState(from ? (own ? from.name : `My ${from.name}`) : '')
  const [plastic, setPlastic] = useState(from && 'material' in from ? from.material : '')
  const [texts, setTexts] = useState<Record<string, string>>(() => Object.fromEntries(FIELDS[kind].map((f) => [f.key, from && value(from, f.key) ? String(value(from, f.key)!.value) : ''])))
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const opened = useRef(false)
  const ready = name.trim() && (kind === 'printer' || plastic.trim()) && FIELDS[kind].every((f) => (f.optional && !texts[f.key]!.trim()) || number(texts[f.key]!) !== null)
  // A copy keeps the units it came with.
  const unit = (f: Field) => (from && value(from, f.key)?.unit) || f.unit
  const save = async () => {
    setBusy(true)
    const id = own && from ? from.id : profileId(name, taken)
    const numbers = Object.fromEntries(FIELDS[kind].map((f) => {
      const n = number(texts[f.key]!)
      return [f.key, n === null ? null : { value: n, unit: unit(f) }]
    }))
    const profile = { id, name: name.trim(), ...numbers, ...(kind === 'material' && { material: plastic.trim().toLowerCase() }) }
    try { onSaved((await api.callTool(projectId!, 'print_save_profile', { [kind]: profile })) as Profiles, id); onClose() }
    catch (e) { setError(errorText(e, `The ${kind} wasn’t saved.`)); setBusy(false) }
  }
  return (
    <dialog ref={(d) => { if (d && !opened.current) { opened.current = true; d.showModal() } }} onClose={onClose} aria-labelledby={`${kind}-form`}
      className="m-auto w-full max-w-md rounded border border-edge2 bg-panel p-5 text-ink backdrop:bg-black/60">
      <form onSubmit={(e) => { e.preventDefault(); void save() }}>
        <h2 id={`${kind}-form`} className="text-lg font-semibold">{own ? `Change ${from!.name}` : `Add your ${kind}`}</h2>
        <p className="mt-1 text-sm text-soft">It’s saved in your settings, for all your projects.</p>
        <label className="mt-3 block text-sm">Name<input className="field mt-1" value={name} onChange={(e) => setName(e.target.value)} /></label>
        {kind === 'material' && <label className="mt-2 block text-sm">Kind of plastic<input className="field mt-1" value={plastic} placeholder="pla, petg, abs…" onChange={(e) => setPlastic(e.target.value)} /></label>}
        <div className="mt-2 grid grid-cols-2 gap-x-4 gap-y-2">
          {FIELDS[kind].map((f) => (
            <label key={f.key} className="flex flex-col justify-end text-sm" title={f.hint}><span>{f.label} <span className="text-soft">({unit(f).replace('^3', '³').replace('deg', '°')})</span></span>
              <input className="field mt-1 font-read" inputMode="decimal" value={texts[f.key]} onChange={(e) => setTexts({ ...texts, [f.key]: e.target.value })} />
              {f.hint && <span className="mt-0.5 text-xs text-soft">{f.hint}</span>}
            </label>
          ))}
        </div>
        {error && <p role="alert" className="mt-3 text-sm text-bad">{error}</p>}
        <div className="mt-4 flex gap-2">
          <button className="btn btn-main" disabled={busy || !ready}><Icon name="check" />Save</button>
          <button type="button" className="btn" onClick={onClose}>Cancel</button>
        </div>
      </form>
    </dialog>
  )
}
