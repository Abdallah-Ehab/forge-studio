import { lazy, Suspense, useEffect, useState } from 'react'
import { useShallow } from 'zustand/react/shallow'
import { AiPanel } from './components/AiPanel'
import { Header, useApproved } from './components/Header'
import { Inspector } from './components/Inspector'
import { Divider, usePaneSize } from './components/Panes'
import { Catch } from './components/Trouble'
import { LessonBar } from './components/LessonBar'
import { ProjectList } from './components/ProjectList'
import { Icon } from './components/ui'
import { useMoment } from './lib/effects'
import { openProject, useStudio } from './state/studio'
import { tabsOf, useUi, type Tab } from './state/ui'
import { CircuitView } from './views/CircuitView'
import { MechanismView } from './views/MechanismView'
import { RequirementsView } from './views/RequirementsView'

// three.js and the code editor are most of the bundle, so they load only when they are needed.
const BuildView = lazy(() => import('./views/BuildView'))
const CadView = lazy(() => import('./views/CadView'))
const CodeView = lazy(() => import('./views/CodeView'))
const MotionView = lazy(() => import('./views/MotionView'))
const PrintView = lazy(() => import('./views/PrintView'))

function useWide(): boolean {
  const query = '(min-width: 1500px)'
  const [wide, setWide] = useState(() => matchMedia(query).matches)
  useEffect(() => {
    const m = matchMedia(query)
    const change = () => setWide(m.matches)
    m.addEventListener('change', change)
    return () => m.removeEventListener('change', change)
  }, [])
  return wide
}

export function App({ mock, initialProject }: { mock: boolean; initialProject: string | null }) {
  const projectId = useStudio((s) => s.projectId)
  const [left, right] = [usePaneSize('agent'), usePaneSize('inspector')]
  // On a small screen, the panel with details only takes room when it has some. While a circuit is built, those are beside it anyway.
  const wide = useWide()
  const details = useUi((s) => wide || (s.selection !== null && !(s.tab === 'circuit' && s.circuitMode === 'edit')))
  const [booted, setBooted] = useState(!mock && !initialProject)
  useEffect(() => {
    if (mock) openProject('demo-pan-tilt')
    else if (initialProject) openProject(initialProject)
    setBooted(true)
  }, [mock, initialProject])
  if (!booted) return null
  if (!projectId) return <ProjectList />
  return (
    <div className="grid h-full grid-rows-[auto_1fr]">
      <Header mock={mock} />
      <div className="flex min-h-0 px-2 pb-2">
        <div className="sheet lit-right grid min-h-0 grid-cols-[minmax(0,1fr)] w-[clamp(280px,22.5vw,360px)] max-w-[40vw] shrink-0" style={{ width: left }}><AiPanel /></div>
        <Divider id="agent" label="Width of the agent panel" axis="x" gap sizes="before" min={180} rest={560} />
        <Workspace mock={mock} />
        {details && <><Divider id="inspector" label="Width of the inspector" axis="x" gap sizes="after" min={160} rest={560} />
        <div className="sheet lit-left grid min-h-0 grid-cols-[minmax(0,1fr)] w-[clamp(220px,18.75vw,300px)] max-w-[40vw] shrink-0" style={{ width: right }}><Inspector /></div></>}
      </div>
    </div>
  )
}

const VIEWS: Record<Tab, () => React.ReactNode> = {
  requirements: () => <RequirementsView />, circuit: () => <CircuitView />, code: () => <CodeView />,
  mechanism: () => <MechanismView />, cad: () => <CadView />, motion: () => <MotionView />, print: () => <PrintView />, build: () => <BuildView />,
}

function Workspace({ mock }: { mock: boolean }) {
  const projectId = useStudio((s) => s.projectId)
  const tabs = useStudio(useShallow((s) => tabsOf(s.view)))
  const chosen = useUi((s) => s.tab)
  const tab = tabs.some((t) => t.id === chosen) ? chosen : 'requirements'
  const setTab = useUi((s) => s.setTab)
  const follow = useUi((s) => s.follow)
  const setFollow = useUi((s) => s.setFollow)
  const conn = useStudio((s) => s.conn)
  const sweep = useMoment(useApproved())
  return (
    <main className="@container relative flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden rounded-md">
      <div className="flex shrink-0 items-stretch border-b border-edge">
        <div role="tablist" aria-label="Workspace" className="flex min-w-0 overflow-x-auto"
          onKeyDown={(e) => {
            const d = e.key === 'ArrowRight' ? 1 : e.key === 'ArrowLeft' ? -1 : 0
            if (!d) return
            const next = tabs[(tabs.findIndex((t) => t.id === tab) + d + tabs.length) % tabs.length]!
            setTab(next.id)
            document.getElementById(`tab-${next.id}`)?.focus()
          }}>
          {tabs.map((t) => (
            <button key={t.id} id={`tab-${t.id}`} role="tab" aria-selected={t.id === tab} aria-controls="view" tabIndex={t.id === tab ? 0 : -1} onClick={() => setTab(t.id)}
              className={`relative px-2.5 py-2 whitespace-nowrap @4xl:px-4 ${t.id === tab ? 'tab-lit font-semibold' : 'text-soft hover:text-ink'}`}>
              {t.label}
            </button>
          ))}
        </div>
        <button aria-pressed={follow} aria-label={follow ? 'Following the agent' : 'Follow the agent'} onClick={() => setFollow(!follow)} title="Switch to whatever the agent is working on"
          className={`mr-3 ml-auto flex shrink-0 items-center gap-1.5 self-center rounded px-2 py-0.5 text-sm whitespace-nowrap ${follow ? 'text-live' : 'text-soft hover:text-ink'}`}>
          <Icon name="eye" /><span className="hidden @4xl:inline">{follow ? 'Following the agent' : 'Follow the agent'}</span>
        </button>
      </div>
      {(tab === 'circuit' || tab === 'code' || tab === 'cad') && projectId && !mock && <LessonBar key={projectId} projectId={projectId} tab={tab} />}
      <div id="view" role="tabpanel" aria-labelledby={`tab-${tab}`} className="screen min-h-0 flex-1 overflow-hidden">
        {conn === 'missing'
          ? <p className="p-8">This project doesn’t exist any more. Go back to the project list to open another one.</p>
          : <Suspense fallback={<p className="p-8 text-soft">Loading…</p>}><Catch at={tab}>{VIEWS[tab]()}</Catch></Suspense>}
      </div>
      {sweep > 0 && <div key={sweep} aria-hidden data-testid="sweep" className="sweep pointer-events-none absolute inset-0 z-30" />}
    </main>
  )
}
