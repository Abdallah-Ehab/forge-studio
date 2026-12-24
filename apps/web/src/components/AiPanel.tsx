import { useState } from 'react'
import { api, useStudio } from '@/state/studio'
import { Feed } from './Feed'
import { GateCard } from './GateCard'
import { QuestionCard } from './QuestionCard'
import { Icon } from './ui'
import { VariantCard } from './VariantCard'

export function AiPanel() {
  return (
    <aside aria-label="Agent" className="flex min-h-0 flex-col">
      <About />
      <Feed />
      <VariantCard />
      <QuestionCard />
      <GateCard />
      <Composer />
    </aside>
  )
}

/** What the project is about, with the things to try in an example. */
function About() {
  const text = useStudio((s) => s.view.project?.description)
  const id = useStudio((s) => s.projectId)
  const [open, setOpen] = useState(true)
  if (!text) return null
  const [intro, list] = text.split('\n\nTry this:\n')
  return (
    <details key={id} open={open} onToggle={(e) => setOpen(e.currentTarget.open)} className="max-h-[45%] shrink-0 overflow-y-auto border-b border-edge px-4 py-2.5 text-sm" data-testid="about">
      <summary className="font-semibold">About this project</summary>
      <p className="mt-1 whitespace-pre-line text-soft">{intro}</p>
      {list && <><p className="mt-2 font-semibold">Try this</p><ol className="mt-1 list-decimal space-y-1 pl-5">{list.split('\n').map((x) => <li key={x}>{x.replace(/^- /, '')}</li>)}</ol></>}
    </details>
  )
}

function Composer() {
  const agent = useStudio((s) => s.live.agent)
  const projectId = useStudio((s) => s.projectId)
  const [text, setText] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const active = agent === 'running' || agent === 'idle'
  const submit = async () => {
    const t = text.trim()
    if (!t || !projectId || busy) return
    setBusy(true)
    try { await api.sendMessage(projectId, t); setText(''); setError(null) }
    catch (e) { setError(e instanceof Error ? e.message : 'The message wasn’t sent.') }
    setBusy(false)
  }
  return (
    <form className="shrink-0 border-t border-edge px-4 pt-3 pb-4" onSubmit={(e) => { e.preventDefault(); void submit() }}>
      <p className="mb-1.5 flex items-center gap-2 text-sm text-soft" data-testid="agent-status">
        {agent === 'running' && <span className="busy size-2.5 rounded-full bg-live" />}
        {agent === 'running' ? 'The agent is working' : agent === 'idle' ? 'The agent is ready'
          : 'No built-in agent is running. Your own agent sees messages when it reads them. Tell it: “Read my messages in Forge.”'}
      </p>
      <div className="flex items-end gap-2">
        <textarea aria-label="Message" rows={2} className="field resize-none" value={text} placeholder={active ? 'Message the agent' : 'Leave a message'}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => { if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); void submit() } }} />
        <button className="btn min-h-9" aria-label="Send" disabled={busy || !text.trim()}><Icon name="send" /></button>
      </div>
      {error && <p role="alert" className="mt-1.5 text-sm text-bad">{error}</p>}
    </form>
  )
}
