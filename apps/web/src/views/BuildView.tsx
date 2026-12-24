import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from 'react'
import { Empty, Icon } from '@/components/ui'
import { errorText, fileUrl } from '@/lib/api'
import { allKeys, keys, savedTicks, saveTicks, type Guide, type Need, type WireEnd } from '@/lib/guide'
import { download, oneAtATime } from '@/lib/print'
import { api, useStudio } from '@/state/studio'

export default function BuildView() {
  const projectId = useStudio((s) => s.projectId)
  const any = useStudio((s) => s.live.partOrder.length > 0 || s.live.circuit.components.length > 0)
  if (!projectId) return null
  if (!any) return <Empty title="Nothing to build yet">When the design has a circuit or 3D parts, you find here how to build it, step by step.</Empty>
  return <Page key={projectId} projectId={projectId} />
}

/** The guide of the live design, made again when something in it changes. */
function useGuide(projectId: string) {
  const [guide, setGuide] = useState<Guide | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(true)
  const design = useStudio((s) => s.live)
  const change = JSON.stringify([design.partVersion, design.printChange, design.code, design.project?.stage, design.runOrder.length, design.requirements.length])
  const load = useMemo(() => oneAtATime(async () => {
    setBusy(true)
    try { setGuide(((await api.callTool(projectId, 'outputs_build_guide', {})) as { guide: Guide }).guide); setError(null) }
    catch (e) { setError(errorText(e, 'The guide couldn’t be made.')) }
    setBusy(false)
  }), [projectId])
  useEffect(() => load(), [load, change, design.assembly, design.circuit])
  return { guide, error, busy, load }
}

const Ticks = createContext<{ ticks: ReadonlySet<string>; toggle: (key: string) => void }>({ ticks: new Set(), toggle: () => undefined })

function Page({ projectId }: { projectId: string }) {
  const { guide, error, busy, load } = useGuide(projectId)
  const [ticks, setTicks] = useState(() => savedTicks(projectId))
  const toggle = useCallback((key: string) => setTicks((old) => {
    const next = new Set(old)
    if (!next.delete(key)) next.add(key)
    saveTicks(projectId, next)
    return next
  }), [projectId])
  if (!guide) {
    return error ? <Empty title="The guide can’t be shown">{error} <button className="btn mt-3" onClick={load}>Try again</button></Empty>
      : <p role="status" className="p-8 text-soft">Drawing the steps. This can take half a minute…</p>
  }
  const every = allKeys(guide)
  const done = every.filter((k) => ticks.has(k)).length
  const needs = (title: string, kind: 'buy' | 'print', list: Need[]) => list.length > 0 && (
    <Section title={title}>
      <ul>{list.map((n) => (
        <li key={keys.need(kind, n)} className="border-b border-edge py-1.5"><Tick id={keys.need(kind, n)} label={n.name}>
          <span className="font-read">{n.quantity} ×</span> {n.link ? <a className="underline underline-offset-3" href={n.link} target="_blank" rel="noreferrer">{n.name}</a> : n.name}
          {n.detail && <span className="text-soft"> {n.detail}</span>}{n.unverified && <span className="text-warn"> Data not confirmed.</span>}
        </Tick></li>
      ))}</ul>
    </Section>
  )
  return (
    <Ticks value={{ ticks, toggle }}><div className="flex h-full flex-col" data-testid="build-page" data-busy={busy}>
      <div className="min-h-0 flex-1 space-y-8 overflow-y-auto px-6 py-5">
        <div><h2 className="text-xl font-semibold">How to build {guide.title}</h2>
          {guide.description && <p className="mt-1 max-w-2xl text-soft">{guide.description}</p>}
          {!guide.final && <p className="mt-2 text-warn">The design isn’t approved yet, so it may still change.</p>}
          {error && <p role="alert" className="mt-2 text-bad">{error} What you see may be old.</p>}</div>
        {needs('Buy', 'buy', guide.buy)}
        {needs('Print', 'print', guide.print)}
        {guide.steps.length > 0 && (
          <Section title="Put it together">
            <ol className="grid gap-4 @3xl:grid-cols-2">{guide.steps.map((s, n) => (
              <li key={keys.step(s)} data-testid="build-step" className={`rounded border bg-panel p-3.5 ${ticks.has(keys.step(s)) ? 'border-edge' : 'border-edge2'}`}>
                <Tick id={keys.step(s)} label={`Step ${n + 1}: ${s.title}`}><b className="font-semibold">{n + 1}. {s.title}</b></Tick>
                {s.text.map((t) => <p key={t} className="mt-1 ml-7 text-sm text-soft">{t}</p>)}
                {s.picture && <img src={fileUrl(projectId, s.picture)} alt={`What it looks like after step ${n + 1}`} loading="lazy" width={640} height={480} className={`mt-2.5 h-auto w-full rounded ${ticks.has(keys.step(s)) ? 'opacity-40' : ''}`} />}
              </li>
            ))}</ol>
          </Section>
        )}
        {guide.wires.length > 0 && (
          <Section title="Connect the wires" note="Work with the power off. The colours are only a suggestion.">
            <ul>{guide.wires.map((w) => (
              <li key={keys.wire(w)} data-testid="build-wire" className="border-b border-edge py-1.5"><Tick id={keys.wire(w)} label={`${w.a.ref} ${w.a.pin} to ${w.b.ref} ${w.b.pin}`}>
                <span className="grid grid-cols-[5.5rem_1fr_1fr] gap-3"><span className="flex items-center gap-2 text-soft"><span className="size-3 shrink-0 rounded-full border border-soft" style={{ background: w.color }} />{w.color}</span><End w={w.a} /><End w={w.b} /></span>
              </Tick></li>
            ))}</ul>
          </Section>
        )}
        {guide.code.length > 0 && (
          <Section title="Upload the code">
            {guide.code.map((c) => <Tick key={c.ref} id={keys.code(c)} label={`Code of ${c.ref}`}>Open the code of {c.ref} in the Arduino IDE, choose the board <b>{c.board}</b> and upload it. <button className="underline underline-offset-3" onClick={() => download(projectId, c.path)}>Download the code</button></Tick>)}
          </Section>
        )}
        {guide.first_test.length > 0 && <Section title="First test"><ul className="space-y-1.5">{guide.first_test.map((t) => <li key={t}><Tick id={keys.test(t)} label={t}>{t}</Tick></li>)}</ul></Section>}
        {guide.verdicts.length > 0 && (
          <Section title="What Forge checked" note="These are calculations and simulations, not measurements of the real thing.">
            <ul>{guide.verdicts.map((v) => (
              <li key={v.requirement} className="flex gap-3 border-b border-edge py-1.5"><Icon name={v.state === 'passed' ? 'check' : v.state === 'failed' ? 'cross' : 'eye'} className={`mt-0.5 ${v.state === 'passed' ? 'text-good' : v.state === 'failed' ? 'text-bad' : 'text-dim'}`} />
                <span className="flex-1">{v.text}</span><span className="text-soft">{v.state === 'passed' ? 'Passed' : v.state === 'failed' ? 'Not met' : 'Not checked. Test it yourself'}</span></li>
            ))}</ul>
          </Section>
        )}
      </div>
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2 border-t border-edge bg-panel px-6 py-2.5 text-sm">
        <p data-testid="build-progress">{done} of {every.length} done{busy && <span className="text-soft"> · Updating…</span>}</p>
        <progress className="h-1.5 w-40 accent-beam" aria-label="Progress" max={every.length} value={done} />
        <button className="btn btn-main ml-auto" onClick={() => download(projectId, guide.file)}><Icon name="download" />Download as a page to print</button>
      </div>
    </div></Ticks>
  )
}

const Tick = ({ id, label, children }: { id: string; label: string; children: ReactNode }) => {
  const { ticks, toggle } = useContext(Ticks)
  return <label className={`flex items-start gap-3 ${ticks.has(id) ? 'text-dim' : ''}`}><input type="checkbox" className="mt-1" aria-label={label} checked={ticks.has(id)} onChange={() => toggle(id)} /><span className="min-w-0 flex-1">{children}</span></label>
}
const End = ({ w }: { w: WireEnd }) => <span><b className="font-semibold">{w.ref}</b> pin <b className="font-read">{w.pin}</b>{w.note && <span className="text-soft"> ({w.note})</span>}<span className="block text-xs text-soft">{w.part}</span></span>
const Section = ({ title, note, children }: { title: string; note?: string; children: ReactNode }) => (
  <section aria-label={title} className="@container"><h3 className="text-lg font-semibold">{title}</h3>{note && <p className="text-sm text-soft">{note}</p>}<div className="mt-2">{children}</div></section>
)
