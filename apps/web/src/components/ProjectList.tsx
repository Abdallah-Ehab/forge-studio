import { useCallback, useEffect, useRef, useState } from 'react'
import { errorText, type LessonInfo, type MadeProject } from '@/lib/api'
import { STAGE } from '@/lib/labels'
import { openLesson } from './LessonBar'
import { api, openProject } from '@/state/studio'
import { useUi } from '@/state/ui'
import type { Project } from '@/types/forge'

interface Example { id: string; title: string; level: 1 | 2 | 3; summary: string; has_code: boolean; has_machine: boolean; to_print: boolean }
const LEVEL = { 1: 'Easy', 2: 'With code', 3: 'More advanced' }

/** Small circuits that are ready to try, for somebody without an idea yet or without an AI. */
function Examples({ onOpen }: { onOpen: (id: string) => void }) {
  const [list, setList] = useState<Example[]>([])
  const [busy, setBusy] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  useEffect(() => { api.examples().then((x) => setList(x as Example[]), () => undefined) }, [])
  if (!list.length) return null
  const start = async ({ id, has_machine, to_print }: Example) => {
    setBusy(id)
    try { onOpen((await api.startExample(id)).id); useUi.getState().set(has_machine ? { tab: 'motion', motionLive: true, follow: false } : to_print ? { tab: 'cad', follow: false } : { tab: 'circuit' }) } catch (e) { setError(errorText(e, 'The example wasn’t opened.')); setBusy(null) }
  }
  return (
    <section aria-label="Examples" className="mt-10">
      <h2 className="text-lg font-semibold">Or try something ready-made</h2>
      <ul className="mt-3 grid gap-2 sm:grid-cols-2">
        {list.map((x) => (
          <li key={x.id}><button type="button" disabled={!!busy} onClick={() => void start(x)} className="flex h-full w-full flex-col rounded border border-edge bg-panel px-3.5 py-2.5 text-left hover:border-beam">
            <span className="flex w-full items-baseline justify-between gap-3"><b className="font-semibold">{x.title}</b><span className="shrink-0 text-xs text-soft">{busy === x.id ? (x.has_machine || x.to_print ? 'Making the 3D parts…' : 'Opening…') : x.has_machine ? 'A whole machine' : x.to_print ? 'To print' : LEVEL[x.level]}</span></span>
            <span className="mt-0.5 block text-sm text-soft">{x.summary}</span></button></li>
        ))}
      </ul>
      {error && <p role="alert" className="mt-2 text-bad">{error}</p>}
    </section>
  )
}

/** The first steps, for somebody who has never built anything. */
function Lessons() {
  const [list, setList] = useState<LessonInfo[]>([])
  const [busy, setBusy] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  useEffect(() => { api.lessons().then(setList, () => undefined) }, [])
  if (!list.length) return null
  const start = async (x: LessonInfo) => {
    setBusy(x.id)
    try { await openLesson(x) } catch (e) { setError(errorText(e, 'The lesson wasn’t opened.')); setBusy(null) }
  }
  return (
    <section aria-label="Lessons" className="mt-10">
      <h2 className="text-lg font-semibold">New to this? Learn by building</h2>
      <p className="mt-1 text-soft">Each lesson takes a few minutes. Forge measures what you build and tells you what is still missing.</p>
      <ol className="mt-3 border-t border-edge">
        {list.map((x, n) => (
          <li key={x.id} className="border-b border-edge"><button type="button" disabled={!!busy} onClick={() => void start(x)} className="group grid w-full grid-cols-[1.75rem_1fr_auto] items-baseline gap-x-2 py-2 text-left">
            <span className="font-read text-soft">{n + 1}</span>
            <span><b className="font-semibold group-hover:underline">{x.title}</b><span className="block text-sm text-soft">{x.teaches}</span></span>
            <span className="text-xs text-soft">{busy === x.id ? 'Opening…' : x.has_code ? 'With code' : x.in_3d ? 'In 3D' : ''}</span>
          </button></li>
        ))}
      </ol>
      {error && <p role="alert" className="mt-2 text-bad">{error}</p>}
    </section>
  )
}

interface Notice { text: string; notes: string[]; id?: string }

const madeNotice = ({ project, notes }: MadeProject): Notice => ({
  id: project.id, notes,
  text: `“${project.name}” is ready, with the whole design. Approvals, chat and recordings don’t come along${project.stale_stages.length ? ', so the later stages are marked out of date until you approve them again' : ''}.`,
})

/** One project, with a menu to rename, copy, save it or put it away. */
function ProjectRow({ p, onOpen, onChanged, onNotice }: { p: Project; onOpen: () => void; onChanged: () => void; onNotice: (n: Notice) => void }) {
  const [name, setName] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState<string | null>(null)
  const menu = useRef<HTMLDetailsElement>(null)
  const make = async (what: string, action: () => Promise<Notice>) => {
    if (menu.current) menu.current.open = false
    setBusy(what)
    setError(null)
    try { onNotice(await action()); onChanged() } catch (e) { setError(errorText(e, 'That didn’t work.')) }
    setBusy(null)
  }
  const save = async (): Promise<Notice> => {
    const link = document.createElement('a')
    link.href = URL.createObjectURL(await api.projectFile(p.id))
    link.download = `${p.id}.forge`
    link.click()
    setTimeout(() => URL.revokeObjectURL(link.href), 60_000)
    return { text: `“${p.name}” was saved as ${link.download}, with the whole design. Approvals, chat and recordings aren’t in the file.`, notes: [] }
  }
  const change = async (args: object) => {
    try { await api.callTool(p.id, 'project_describe', args); setName(null); setError(null); onChanged() } catch (e) { setError(errorText(e, 'That didn’t work.')) }
  }
  return (
    <li className="group border-b border-edge">
      {name === null ? (
        <div className="flex items-baseline gap-3">
          <button onClick={onOpen} className="flex min-w-0 flex-1 items-baseline justify-between gap-4 py-2.5 text-left hover:underline">
            <span className="font-medium">{p.name}</span><span className="shrink-0 text-sm text-soft">{busy ?? STAGE[p.stage]}</span></button>
          <details ref={menu} className="relative shrink-0 text-sm" onBlur={(e) => { if (!e.currentTarget.contains(e.relatedTarget)) e.currentTarget.open = false }}>
            <summary className="cursor-pointer list-none rounded px-1.5 text-soft hover:text-ink" aria-label={`Options for ${p.name}`}>⋯</summary>
            <div className="absolute top-full right-0 z-10 grid w-40 rounded border border-edge2 bg-raised py-1">
              <button className="px-3 py-1 text-left hover:bg-panel" onClick={() => setName(p.name)}>Rename</button>
              <button className="px-3 py-1 text-left hover:bg-panel" disabled={!!busy} onClick={() => void make('Copying…', async () => madeNotice(await api.copyProject(p.id)))}>Make a copy</button>
              <button className="px-3 py-1 text-left hover:bg-panel" disabled={!!busy} onClick={() => void make('Saving…', save)}>Save as a file</button>
              <button className="px-3 py-1 text-left hover:bg-panel" onClick={() => void change({ archived: !p.archived })}>{p.archived ? 'Take it out again' : 'Put away'}</button>
            </div>
          </details>
        </div>
      ) : (
        <form className="flex gap-2 py-1.5" onSubmit={(e) => { e.preventDefault(); if (name.trim()) void change({ name: name.trim() }) }}>
          <input className="field" aria-label="New name" autoFocus maxLength={100} value={name} onChange={(e) => setName(e.target.value)} onKeyDown={(e) => { if (e.key === 'Escape') setName(null) }} />
          <button className="btn btn-main" disabled={!name.trim()}>Save</button><button type="button" className="btn" onClick={() => setName(null)}>Cancel</button>
        </form>
      )}
      {error && <p role="alert" className="pb-1.5 text-sm text-bad">{error}</p>}
    </li>
  )
}

export function ProjectList() {
  const [projects, setProjects] = useState<Project[] | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [createError, setCreateError] = useState<string | null>(null)
  const [name, setName] = useState('')
  const [idea, setIdea] = useState('')
  const [search, setSearch] = useState('')
  const [archive, setArchive] = useState(false)
  const [notice, setNotice] = useState<Notice | null>(null)
  const [fileState, setFileState] = useState<{ busy: boolean; error?: string }>({ busy: false })
  const words = search.toLowerCase().split(/\s+/).filter(Boolean)
  const away = projects?.filter((p) => p.archived).length ?? 0
  const shown = (projects ?? []).filter((p) => !!p.archived === (archive && away > 0) && words.every((w) => `${p.name} ${p.description}`.toLowerCase().includes(w)))
  const load = useCallback(() => {
    api.projects().then((p) => { setProjects(p); setError(null) }, (e: Error) => setError(e.message))
  }, [])
  useEffect(() => {
    load()
    // Agents in other processes create projects too, and there's no event stream until one is open.
    const timer = setInterval(() => { if (!document.hidden) load() }, 2000)
    return () => clearInterval(timer)
  }, [load])
  const open = (id: string) => { history.replaceState(null, '', `/?project=${encodeURIComponent(id)}`); openProject(id) }
  const create = async () => {
    try {
      const p = await api.createProject(name.trim(), idea.trim())
      open(p.id)
      if (idea.trim()) await api.sendMessage(p.id, idea.trim())
    } catch (e) { setCreateError(errorText(e, 'The project wasn’t created.')) }
  }
  const openFile = async (file: File) => {
    setFileState({ busy: true })
    setNotice(null)
    try { setNotice(madeNotice(await api.openProjectFile(file))); setFileState({ busy: false }); load() } catch (e) { setFileState({ busy: false, error: errorText(e, 'The file wasn’t opened.') }) }
  }
  return (
    <div className="graticule h-full overflow-y-auto">
      <main className="mx-auto grid max-w-5xl gap-12 px-6 py-16 md:grid-cols-[3fr_2fr]">
        <form onSubmit={(e) => { e.preventDefault(); void create() }} className="self-start">
          <h1 className="text-[40px] leading-[1.15] font-bold tracking-tight">What do you want to build?</h1>
          <textarea aria-label="Describe your idea" rows={5} className="field mt-6 text-lg" value={idea} onChange={(e) => setIdea(e.target.value)}
            placeholder="A motorized camera slider, 60 cm long, that runs from a USB-C power bank" />
          <div className="mt-3 flex gap-2">
            <input aria-label="Project name" className="field" placeholder="Project name" value={name} onChange={(e) => setName(e.target.value)} required maxLength={100} />
            <button className="btn btn-main shrink-0" disabled={!name.trim()}>Create project</button>
          </div>
          {createError && <p role="alert" className="mt-3 text-bad">{createError}</p>}
          <p className="mt-3 text-soft">Forge designs and simulates it with you, and stops for your approval at each stage.</p>
          <Lessons />
          <Examples onOpen={open} />
        </form>
        <section className="sheet lit-left self-start p-5">
          <h2 className="text-lg font-semibold">Your projects</h2>
          {error && <div role="alert" className="mt-3"><p>{error}</p><button className="btn mt-2" onClick={load}>Try again</button></div>}
          {projects?.length === 0 && <p className="mt-2 text-soft">None yet. Describe one to start.</p>}
          {projects && projects.length > 6 && <input className="field mt-3" type="search" aria-label="Find a project" placeholder="Find a project" value={search} onChange={(e) => setSearch(e.target.value)} />}
          {notice && (
            <div role="status" className="mt-3 rounded border border-edge2 bg-raised px-3 py-2 text-sm">
              <p>{notice.text}</p>
              {notice.notes.map((n) => <p key={n} className="mt-1 text-soft">{n}</p>)}
              <div className="mt-2 flex gap-2">{notice.id && <button className="btn" onClick={() => open(notice.id!)}>Open it</button>}<button className="btn" onClick={() => setNotice(null)}>Close</button></div>
            </div>
          )}
          <ul className="mt-2" aria-label="Projects">
            {shown.map((p) => <ProjectRow key={p.id} p={p} onOpen={() => open(p.id)} onChanged={load} onNotice={setNotice} />)}
          </ul>
          {!!projects?.length && !shown.length && <p className="mt-2 text-soft">{words.length ? 'No project matches.' : 'All projects are put away.'}</p>}
          {away > 0 && <button className="mt-3 block text-sm text-soft underline underline-offset-3 hover:text-ink" aria-pressed={archive} onClick={() => setArchive(!archive)}>{archive ? 'Back to the current projects' : `Projects that you put away (${away})`}</button>}
          <label className={`btn mt-4 w-fit focus-within:outline-2 focus-within:outline-beam ${fileState.busy ? 'opacity-60' : 'cursor-pointer'}`}>
            {fileState.busy ? 'Opening the file…' : 'Open a project file…'}
            <input type="file" accept=".forge" className="sr-only" disabled={fileState.busy} onChange={(e) => { const file = e.target.files?.[0]; e.target.value = ''; if (file) void openFile(file) }} />
          </label>
          {fileState.error && <p role="alert" className="mt-2 text-sm text-bad">{fileState.error}</p>}
          <a className="mt-4 block w-fit text-soft underline underline-offset-3 hover:text-ink" href="/?mock=1">Watch the demo</a>
        </section>
      </main>
    </div>
  )
}
