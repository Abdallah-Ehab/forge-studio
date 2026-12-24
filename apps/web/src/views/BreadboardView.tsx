import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { BreadboardDrawing } from '@/components/BreadboardDrawing'
import { BreadboardSteps } from '@/components/BreadboardSteps'
import { CircuitModes } from '@/components/CircuitModes'
import { Empty, Icon } from '@/components/ui'
import { errorText } from '@/lib/api'
import { aboutHole, nextStep, stepKey, type Breadboard, type BreadboardPlan } from '@/lib/breadboard'
import { useTicks } from '@/lib/guide'
import { download, oneAtATime } from '@/lib/print'
import { api, useStudio } from '@/state/studio'

export function BreadboardView() {
  const projectId = useStudio((s) => s.projectId)
  if (!projectId) return null
  return <div className="flex h-full flex-col"><Page key={projectId} projectId={projectId} /></div>
}

/** The plan on the server, read again when it or the circuit changes. */
export function useBreadboard(projectId: string) {
  const [data, setData] = useState<Breadboard | null>(null)
  const [error, setError] = useState<string | null>(null)
  const change = useStudio((s) => s.live.breadboardChange)
  const circuit = useStudio((s) => s.live.circuit)
  const draft = useStudio((s) => s.live.fresh.draft)
  const alive = useRef(true)
  useEffect(() => { alive.current = true; return () => { alive.current = false } }, [])
  const load = useMemo(() => oneAtATime(async () => {
    try {
      const next = (await api.callTool(projectId, 'breadboard_get', { drawing: true })) as Breadboard
      if (alive.current) { setData(next); setError(null) }
    } catch (e) { if (alive.current) setError(errorText(e, 'The breadboard plan couldn’t be read.')) }
  }), [projectId])
  useEffect(() => load(), [load, change, circuit, draft])
  return { data, error, load }
}

function Page({ projectId }: { projectId: string }) {
  const { data, error, load } = useBreadboard(projectId)
  const [busy, setBusy] = useState(false)
  const [failed, setFailed] = useState<string | null>(null)
  const make = async (size: 'auto' | 'half' | 'full' = 'auto') => {
    setBusy(true)
    setFailed(null)
    try { await api.callTool(projectId, 'breadboard_make', { size }); load() }
    catch (e) { setFailed(errorText(e, 'No plan could be made.')) }
    setBusy(false)
  }
  const print = async () => {
    setFailed(null)
    try { download(projectId, ((await api.callTool(projectId, 'breadboard_print', {})) as { path: string }).path) }
    catch (e) { setFailed(errorText(e, 'The page couldn’t be made.')) }
  }
  const plan = data?.plan
  const good = !!data?.check?.ok
  const bar = (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-2 border-b border-edge bg-panel px-3 py-1.5 text-sm">
      <CircuitModes />
      {plan && (
        <>
          <span className="text-soft">{data.board}, {plan.wires.length} wires</span>
          <label className="flex items-center gap-1.5 text-soft">Size
            <select aria-label="Size of the breadboard" className="field w-auto py-0.5" disabled={busy} value={plan.size} onChange={(e) => void make(e.target.value as 'half' | 'full')}>
              <option value="half">400 holes</option><option value="full">830 holes</option>
            </select>
          </label>
          <button className="btn" disabled={!good || data.stale} onClick={() => void print()}><Icon name="download" />Download as a page to print</button>
        </>
      )}
      {busy && <span role="status" className="text-soft">Finding places for the parts…</span>}
    </div>
  )
  if (!data) return <>{bar}<div className="min-h-0 flex-1">{error ? <Empty title="The plan can’t be shown">{error} <button className="btn mt-3" onClick={() => void make()}>Make a new one</button>{failed && <span role="alert" className="mt-3 block text-bad">{failed}</span>}</Empty> : <p className="p-8 text-soft">Opening the plan…</p>}</div></>
  if (!plan || !data.drawing) return <>{bar}<Start busy={busy} error={failed} onMake={() => void make()} /></>
  return (
    <>
      {bar}
      {data.stale && (
        <div role="status" className="flex flex-wrap items-center gap-x-3 gap-y-1 border-b border-edge bg-raised px-3 py-1.5 text-sm">
          <Icon name="warn" className="text-warn" /><span>The circuit has changed since this plan was made: {data.changes.slice(0, 3).join(', ')}{data.changes.length > 3 && ` and ${data.changes.length - 3} more changes`}.</span>
          <button className="btn" disabled={busy} onClick={() => void make()}>Plan it again</button>
        </div>
      )}
      {(error || failed) && <p role="alert" className="border-b border-edge px-3 py-1.5 text-sm text-bad">{failed ?? error}</p>}
      {good ? <Plan key={projectId} projectId={projectId} data={data} plan={plan} drawing={data.drawing} />
        : <Empty title="This plan is wrong">It doesn’t match its circuit, so don’t build from it: {[...data.check!.mistakes, ...data.check!.shorts, ...data.check!.missing].slice(0, 3).join('; ')}. <button className="btn mt-3" disabled={busy} onClick={() => void make()}>Make a new one</button></Empty>}
    </>
  )
}

function Start({ busy, error, onMake }: { busy: boolean; error: string | null; onMake: () => void }) {
  const any = useStudio((s) => s.live.circuit.components.length > 0 || !!s.live.fresh.draft)
  return (
    <div className="min-h-0 flex-1"><Empty title="Build it on a breadboard">
      A breadboard holds parts and wires without soldering. Forge finds a hole for every leg and every wire, checks the result, and guides you step by step.
      {!any && <span className="mt-2 block">Build a circuit first, in “Build and try”.</span>}
      <span className="mt-3 block"><button className="btn btn-main" disabled={busy} onClick={onMake}>Plan the breadboard</button></span>
      {error && <span role="alert" className="mt-3 block text-bad">{error}</span>}
    </Empty></div>
  )
}

function Plan({ projectId, data, plan, drawing }: { projectId: string; data: Breadboard; plan: BreadboardPlan; drawing: string }) {
  const [ticks, toggle] = useTicks(projectId)
  const [at, setAt] = useState<number | null>(null) // the step in the mode with one thing at a time
  const [look, setLook] = useState<number | null>(null)
  const [picked, setPicked] = useState<number | null>(null)
  const [hole, setHole] = useState<string | null>(null)
  const list = useRef<HTMLDivElement>(null)
  const last = plan.steps.length - 1
  const now = at === null ? null : Math.min(at, last)
  const lit = now ?? look ?? picked
  const pick = useCallback((step: number | null) => { setPicked(step); setHole(null); setLook(null) }, [])
  useEffect(() => { setPicked(null); setHole(null); setLook(null) }, [plan])
  useEffect(() => {
    if (picked !== null) list.current?.querySelectorAll('[data-testid=breadboard-step]')[picked]?.scrollIntoView({ block: 'nearest' })
  }, [picked])
  const done = plan.steps.filter((s) => ticks.has(stepKey(s))).length
  const step = now === null ? null : plan.steps[now]!
  const facts = hole ? aboutHole(plan, hole) : null
  return (
    <div className="@container min-h-0 flex-1" data-testid="breadboard-page"><div className="flex h-full flex-col @6xl:flex-row">
      <div className="graticule flex h-3/5 min-w-0 shrink-0 flex-col @6xl:h-auto @6xl:flex-1 @6xl:shrink">
        <div className="min-h-0 flex-1">
          <BreadboardDrawing fit drawing={drawing} steps={plan.steps} size={plan.size} upTo={now} lit={lit} hole={hole}
            onStep={(n) => (now === null ? pick(n) : setHole(null))} onHole={(key) => { setHole(key); setPicked(null); setLook(null) }} />
        </div>
        {step && now !== null ? (
          <section aria-label="This step" className="border-t border-edge bg-panel px-5 py-3">
            <div className="flex items-start gap-4">
              <div className="min-w-0 flex-1" aria-live="polite"><p className="text-sm text-soft">Step {now + 1} of {plan.steps.length}</p>
                <h2 className="text-lg font-semibold">{step.title}</h2>{step.text.map((t) => <p key={t}>{t}</p>)}</div>
              <div className="flex shrink-0 gap-2">
                <button className="btn" onClick={() => setAt(null)}>Show everything</button>
                <button className="btn" disabled={now === 0} onClick={() => setAt(now - 1)}>Back</button>
                <button className="btn btn-main" onClick={() => { if (!ticks.has(stepKey(step))) toggle(stepKey(step)); setAt(now === last ? null : now + 1) }}>{now === last ? 'Done' : 'Done, next step'}</button>
              </div>
            </div>
          </section>
        ) : (
          <div className="flex items-center gap-4 border-t border-edge bg-panel px-5 py-2.5 text-sm">
            <p data-testid="breadboard-progress">{done} of {plan.steps.length} steps done</p>
            <progress className="h-1.5 w-40 accent-beam" aria-label="Progress" max={plan.steps.length} value={done} />
            <button className="btn btn-main ml-auto" onClick={() => { setHole(null); setPicked(null); setLook(null); setAt(nextStep(plan, ticks)) }}>One step at a time</button>
          </div>
        )}
      </div>
      <aside ref={list} aria-label="Steps" className="min-h-0 flex-1 space-y-4 overflow-y-auto border-t border-edge bg-panel px-3 py-3 text-sm @6xl:w-96 @6xl:flex-none @6xl:border-l @6xl:border-t-0">
        {facts && (
          <section aria-label="This hole" className="rounded border border-live bg-raised px-3 py-2">
            <h2 className="font-semibold">{facts.name}{facts.net && <span className="font-normal text-soft"> · {facts.net}</span>}</h2>
            <p>{facts.here ? `In it: ${facts.here}.` : 'Nothing goes in here.'} <span className="text-soft">{facts.strip}</span></p>
            {facts.others.length > 0 && <p className="text-soft">Connected with {facts.others.join('; ')}.</p>}
          </section>
        )}
        {plan.warnings.map((w) => <p key={w} data-testid="breadboard-warning" className="flex gap-2"><Icon name="warn" className="mt-0.5 shrink-0 text-warn" /><span>{w}</span></p>)}
        <BreadboardSteps plan={plan} ticks={ticks} toggle={toggle} lit={lit} onLook={(n) => { if (now === null) { setLook(n); if (n !== null) setHole(null) } }} />
        <Notes title="Good to know" items={plan.notes} open />
        {plan.beside.some((b) => b.pins.length) && <Notes title="Beside the breadboard" items={plan.beside.filter((b) => b.pins.length).map((b) => `${b.ref}, ${b.name}. ${b.why} ${b.how}`)} />}
        <Notes title="What Forge doesn’t check" items={data.not_checked} />
        <p className="flex gap-2 text-soft"><Icon name="check" className="mt-0.5 text-good" />Compared with the circuit by the strips of a real breadboard: all {data.check!.connections} connections are there, and nothing else is connected.</p>
        <details className="text-soft"><summary>Where these facts come from</summary><ul className="mt-1 space-y-1">{data.sources.map((s) => <li key={s} className="break-all"><a className="underline" href={s} target="_blank" rel="noreferrer">{s}</a></li>)}</ul></details>
      </aside>
    </div></div>
  )
}

const Notes = ({ title, items, open }: { title: string; items: string[]; open?: boolean }) => (
  <details open={open}><summary className="font-semibold">{title}</summary><ul className="mt-1 list-disc space-y-1 pl-4 text-soft">{items.map((n) => <li key={n}>{n}</li>)}</ul></details>
)
