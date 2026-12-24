import { createContext, useContext, useEffect, useMemo, useState, type ReactNode } from 'react'
import { BreadboardDrawing } from '@/components/BreadboardDrawing'
import { BreadboardSteps } from '@/components/BreadboardSteps'
import { Empty, Icon, Segmented } from '@/components/ui'
import { errorText, fileUrl } from '@/lib/api'
import { allKeys, keys, useTicks, type Guide, type Need, type WireEnd } from '@/lib/guide'
import type { BreadboardPlan } from '@/lib/breadboard'
import { download, oneAtATime } from '@/lib/print'
import { api, useStudio } from '@/state/studio'
import { useUi } from '@/state/ui'
import { useBreadboard } from './BreadboardView'

export default function BuildView() {
  const projectId = useStudio((s) => s.projectId)
  if (!projectId) return null
  return <Page key={projectId} projectId={projectId} />
}

/** The guide of the live design, made again when something in it changes. */
function useGuide(projectId: string) {
  const [guide, setGuide] = useState<Guide | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(true)
  const design = useStudio((s) => s.live)
  const change = JSON.stringify([design.partVersion, design.printChange, design.breadboardChange, design.code, design.project?.stage, design.runOrder.length, design.requirements.length])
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
  const [ticks, toggle] = useTicks(projectId)
  const [asList, setAsList] = useState(false)
  if (!guide) {
    if (error?.includes('nothing to build')) return <Empty title="Nothing to build yet">When there is a circuit or a 3D part, you find here how to build it, step by step.</Empty>
    return error ? <Empty title="The guide can’t be shown">{error} <button className="btn mt-3" onClick={load}>Try again</button></Empty>
      : <p role="status" className="p-8 text-soft">Drawing the steps. This can take half a minute…</p>
  }
  const every = allKeys(guide, asList)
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
          {guide.description && <p className="mt-1 max-w-2xl whitespace-pre-line text-soft">{guide.description.split('\n\nTry this:')[0]}</p>}
          {!guide.final && <p className="mt-2 text-warn">This is a draft that nobody approved yet, so it may still change.</p>}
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
          <Section title={guide.breadboard && !asList ? 'Build the circuit on a breadboard' : 'Connect the wires'} note="Work with the power off. The colours are only a suggestion.">
            {guide.breadboard ? <Segmented label="How to show the wiring" value={asList ? 'list' : 'board'} onChange={(v) => setAsList(v === 'list')} options={[{ value: 'board', label: 'Hole by hole' }, { value: 'list', label: 'List of wires' }]} />
              : <p className="text-sm text-soft">Do you use a breadboard? <button className="underline underline-offset-3" onClick={() => { useUi.getState().setTab('circuit'); useUi.getState().set({ circuitMode: 'breadboard' }) }}>Plan it hole by hole</button></p>}
            {guide.breadboard && !asList ? <OnBreadboard projectId={projectId} plan={guide.breadboard} /> : <ul>{guide.wires.map((w) => (
              <li key={keys.wire(w)} data-testid="build-wire" className="border-b border-edge py-1.5"><Tick id={keys.wire(w)} label={`${w.a.ref} ${w.a.pin} to ${w.b.ref} ${w.b.pin}`}>
                <span className="grid grid-cols-[5.5rem_1fr_1fr] gap-3"><span className="flex items-center gap-2 text-soft"><span className="size-3 shrink-0 rounded-full border border-soft" style={{ background: w.color }} />{w.color}</span><End w={w.a} /><End w={w.b} /></span>
              </Tick></li>
            ))}</ul>}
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

function OnBreadboard({ projectId, plan }: { projectId: string; plan: BreadboardPlan }) {
  const { ticks, toggle } = useContext(Ticks)
  const { data } = useBreadboard(projectId)
  const [lit, setLit] = useState<number | null>(null)
  return (
    <div className="mt-3 grid gap-4 @4xl:grid-cols-2">
      <div>{data?.drawing && <div className="graticule rounded border border-edge @4xl:sticky @4xl:top-0"><BreadboardDrawing drawing={data.drawing} steps={plan.steps} size={plan.size} lit={lit} onStep={setLit} /></div>}
        {plan.warnings.map((w) => <p key={w} className="mt-2 flex gap-2 text-sm"><Icon name="warn" className="mt-0.5 shrink-0 text-warn" /><span>{w}</span></p>)}</div>
      <div className="text-sm"><BreadboardSteps plan={plan} ticks={ticks} toggle={toggle} lit={lit} onLook={setLit} /></div>
    </div>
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
