import { useCallback, useEffect, useMemo, useState } from 'react'
import { BedLayout } from '@/components/BedLayout'
import { PrintProfiles } from '@/components/PrintProfiles'
import { SplitPart } from '@/components/SplitPart'
import { Empty, Icon, Reading } from '@/components/ui'
import { errorText } from '@/lib/api'
import { CHECK, download, oneAtATime, totalWeight, type PartPrint, type PrintCheck, type PrintProfiles as Profiles, type PrintReport } from '@/lib/print'
import { prettyUnit } from '@/lib/units'
import { api, useStudio } from '@/state/studio'

export default function PrintView() {
  const projectId = useStudio((s) => s.projectId)
  const any = useStudio((s) => s.live.partOrder.length > 0)
  if (!projectId) return null
  if (!any) return <Empty title="No parts to print yet">When the project has 3D parts, you can check them for your printer here and download them.</Empty>
  return <Page key={projectId} projectId={projectId} />
}

/** The checks, made again whenever a part, the assembly or a choice changes. */
function useReport(projectId: string) {
  const [report, setReport] = useState<PrintReport | null>(null)
  const [profiles, setProfiles] = useState<Profiles | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(true)
  const change = useStudio((s) => s.live.printChange)
  const versions = useStudio((s) => s.live.partVersion)
  const assembly = useStudio((s) => s.live.assembly)
  const parts = JSON.stringify(versions)
  const load = useMemo(() => oneAtATime(async () => {
    setBusy(true)
    try {
      const [list, found] = await Promise.all([api.callTool(projectId, 'print_list_profiles', {}), api.callTool(projectId, 'print_check_parts', {})])
      setProfiles(list as Profiles)
      setReport(found as PrintReport)
      setError(null)
    } catch (e) { setError(errorText(e, 'The parts couldn’t be checked.')) }
    setBusy(false)
  }), [projectId])
  useEffect(() => load(), [load, change, parts, assembly])
  const changed = useCallback((p: Profiles) => { setProfiles(p); load() }, [load])
  return { report, profiles, error, busy, load, changed }
}

function Page({ projectId }: { projectId: string }) {
  const { report, profiles, error, busy, load, changed } = useReport(projectId)
  const [off, setOff] = useState<ReadonlySet<string>>(new Set())
  const [saving, setSaving] = useState(false)
  const version = useStudio((s) => JSON.stringify(s.live.partVersion))
  const [failed, setFailed] = useState<string | null>(null)
  if (!report || !profiles) {
    return error ? <Empty title="The parts can’t be shown">{error} <button className="btn mt-3" onClick={load}>Try again</button></Empty>
      : <p role="status" className="p-8 text-soft">Checking the parts…</p>
  }
  const printed = report.parts.filter((p) => p.make === 'print')
  const other = report.parts.filter((p) => p.make === 'buy')
  const ticked = printed.filter((p) => !off.has(p.part_id))
  const weight = totalWeight(ticked)
  const attempt = async (job: () => Promise<unknown>, fallback: string) => {
    setSaving(true)
    try { await job(); setFailed(null) } catch (e) { setFailed(errorText(e, fallback)) }
    setSaving(false)
  }
  const setPart = (part_id: string, args: object) => attempt(() => api.callTool(projectId, 'print_set_part', { part_id, ...args }), 'The change wasn’t saved.')
  const zip = () => attempt(async () => {
    const out = (await api.callTool(projectId, 'outputs_export', { contents: ['print'], part_ids: ticked.map((p) => p.part_id) })) as { path: string }
    download(projectId, out.path)
  }, 'The files weren’t made.')
  const single = (id: string) => attempt(async () => {
    const out = (await api.callTool(projectId, 'cad_export', { part_ids: [id], formats: ['stl'] })) as { files: string[] }
    download(projectId, out.files[0]!)
  }, 'The file wasn’t made.')
  const toggle = (id: string) => { const next = new Set(off); if (!next.delete(id)) next.add(id); setOff(next) }
  return (
    <div className="flex h-full flex-col" data-testid="print-page" data-busy={busy}>
      <div className="min-h-0 flex-1 space-y-6 overflow-y-auto px-6 py-5">
        <PrintProfiles plan={report.plan} profiles={profiles} outdated={report.outdated} onProfiles={changed} />
        {error && <p role="alert" className="text-sm text-bad">{error} The results below may be old.</p>}
        <section aria-label="Parts to print">
          <h2 className="text-lg font-semibold">Parts to print</h2>
          <p className="mt-0.5 text-sm text-soft">Estimates from the shape of each part, not a slicer result.{busy && ' Checking again…'}</p>
          {!printed.length && <p className="mt-3 text-soft">No part is marked for printing.</p>}
          <ul className="mt-3 space-y-3">
            {printed.map((p) => <Printed key={p.part_id} p={p} profiles={profiles} on={!off.has(p.part_id)} busy={saving} onToggle={() => toggle(p.part_id)} onSet={(a) => void setPart(p.part_id, a)} onDownload={() => void single(p.part_id)} />)}
          </ul>
        </section>
        {printed.length > 0 && <BedLayout key={JSON.stringify([report.plan, ticked.map((p) => [p.part_id, p.quantity, p.size?.value]), version])} projectId={projectId} parts={ticked.map((p) => p.part_id)} ready={!!report.plan.printer && ticked.every((p) => p.material)} />}
        {other.length > 0 && (
          <section aria-label="Parts to buy">
            <h2 className="text-lg font-semibold">Bought, or made in another way</h2>
            <ul className="mt-2 text-sm">
              {other.map((p) => (
                <li key={p.part_id} className="flex items-center gap-3 border-b border-edge py-1.5">
                  <span className="flex-1">{p.name} <Count p={p} /></span>
                  {p.guessed && <span className="text-soft">Forge’s guess</span>}
                  <button className="btn" aria-label={`Print ${p.name}`} disabled={saving} onClick={() => void setPart(p.part_id, { make: 'print' })}>Print it instead</button>
                </li>
              ))}
            </ul>
          </section>
        )}
        <details className="text-sm text-soft"><summary>What these checks don’t tell you</summary><ul className="mt-1 list-disc space-y-1 pl-5">{report.notes.map((n) => <li key={n}>{n}</li>)}</ul></details>
      </div>
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2 border-t border-edge bg-panel px-6 py-2.5 text-sm">
        <p data-testid="print-total">{ticked.length} of {printed.length} parts ticked{ticked.length > 0 && weight !== null && `, at most ${Math.round(weight)} g if printed solid`}</p>
        {failed && <p role="alert" className="text-bad">{failed}</p>}
        <button className="btn btn-main ml-auto" disabled={saving || !ticked.length} onClick={() => void zip()}><Icon name="download" />Download ticked parts (ZIP)</button>
      </div>
    </div>
  )
}

const Count = ({ p }: { p: PartPrint }) => <span className="text-soft">{p.quantity ? `× ${p.quantity}` : 'not in the assembly'}</span>

function Printed({ p, profiles, on, busy, onToggle, onSet, onDownload }: {
  p: PartPrint; profiles: Profiles; on: boolean; busy: boolean; onToggle: () => void; onSet: (args: object) => void; onDownload: () => void
}) {
  const own = p.own_material ? p.material : null
  return (
    <li data-testid={`print-${p.part_id}`} className="rounded border border-edge bg-panel px-3.5 py-2.5">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-1.5">
        <label className="flex min-w-40 flex-1 items-center gap-2.5 text-base font-semibold"><input type="checkbox" checked={on} onChange={onToggle} />{p.name} <span className="font-normal"><Count p={p} /></span></label>
        {p.size && <span className="font-read text-sm">{p.size.value.map((v) => Number(v.toFixed(1))).join(' × ')} <span className="text-soft">{prettyUnit(p.size.unit)}</span></span>}
        {p.weight && <span className="text-sm text-soft" title="One piece, if printed solid">up to <Reading v={p.weight} /></span>}
        <button className="btn" aria-label={`Download ${p.name} as STL`} disabled={busy} onClick={onDownload}><Icon name="download" />STL</button>
      </div>
      <ul className="mt-2 space-y-1 text-sm">{p.checks.map((c) => <Check key={c.id} c={c} />)}</ul>
      <SplitPart p={p} busy={busy} />
      {p.orientation && (
        <div className="mt-2 flex gap-2 text-sm"><Icon name="turn" className="mt-0.5 text-beam" />
          <p><b className="font-semibold">{p.orientation.text}</b> <span className="text-soft">{p.orientation.reason}</span></p></div>
      )}
      <div className="mt-2 flex flex-wrap items-center gap-x-4 gap-y-1.5 text-sm">
        <label className="flex items-center gap-2 text-soft">Material
          <select aria-label={`Material of ${p.name}`} className="field w-auto py-0.5" disabled={busy} value={own?.id ?? ''} onChange={(e) => onSet(e.target.value ? { material_id: e.target.value } : { use_project_material: true })}>
            <option value="">Same as the project</option>
            {own && !profiles.materials.some((m) => m.id === own.id) && <option value={own.id}>{own.name}</option>}
            {profiles.materials.map((m) => <option key={m.id} value={m.id}>{m.name}</option>)}
          </select>
        </label>
        {p.guessed && <span className="ml-auto text-soft">Printing it is Forge’s guess</span>}
        <button className={`btn ${p.guessed ? '' : 'ml-auto'}`} aria-label={`Buy ${p.name}`} disabled={busy} onClick={() => onSet({ make: 'buy' })}>I’ll buy it or make it another way</button>
      </div>
    </li>
  )
}

const MARK: Record<PrintCheck['status'], { icon: 'check' | 'warn' | 'cross' | 'eye'; color: string; label: string }> = {
  ok: { icon: 'check', color: 'text-good', label: 'Fine' }, warning: { icon: 'warn', color: 'text-warn', label: 'Look at this' },
  problem: { icon: 'cross', color: 'text-bad', label: 'Problem' }, not_checked: { icon: 'eye', color: 'text-dim', label: 'Not checked' },
}

function Check({ c }: { c: PrintCheck }) {
  const m = MARK[c.status]
  return (
    <li data-check={c.id} data-status={c.status} className="flex gap-2">
      <Icon name={m.icon} className={`mt-0.5 ${m.color}`} />
      <span className="w-16 shrink-0 text-soft">{CHECK[c.id]}</span>
      <span><span className={c.status === 'ok' ? 'sr-only' : `font-semibold ${m.color}`}>{m.label}{c.status === 'ok' ? ': ' : '. '}</span>{c.text}</span>
    </li>
  )
}
