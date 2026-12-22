import { useCallback, useEffect, useState } from 'react'
import { errorText } from '@/lib/api'
import { STAGE } from '@/lib/labels'
import { api, openProject } from '@/state/studio'
import type { Project } from '@/types/forge'

export function ProjectList() {
  const [projects, setProjects] = useState<Project[] | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [createError, setCreateError] = useState<string | null>(null)
  const [name, setName] = useState('')
  const [idea, setIdea] = useState('')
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
        </form>
        <section className="sheet lit-left self-start p-5">
          <h2 className="text-lg font-semibold">Your projects</h2>
          {error && <div role="alert" className="mt-3"><p>{error}</p><button className="btn mt-2" onClick={load}>Try again</button></div>}
          {projects?.length === 0 && <p className="mt-2 text-soft">None yet. Describe one to start.</p>}
          <ul className="mt-2">
            {projects?.map((p) => (
              <li key={p.id} className="border-b border-edge"><button onClick={() => open(p.id)} className="flex w-full items-baseline justify-between gap-4 py-2.5 text-left hover:underline">
                <span className="font-medium">{p.name}</span><span className="shrink-0 text-sm text-soft">{STAGE[p.stage]}</span></button></li>
            ))}
          </ul>
          <a className="mt-4 inline-block text-soft underline underline-offset-3 hover:text-ink" href="/?mock=1">Watch the demo</a>
        </section>
      </main>
    </div>
  )
}
