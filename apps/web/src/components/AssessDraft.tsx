import { useEffect, useRef, useState } from 'react'
import { errorText } from '@/lib/api'
import { assessRequest } from '@/lib/assess'
import { api, useStudio } from '@/state/studio'
import { Icon } from './ui'

/** Asks the built-in agent for its opinion, or gives the user a sentence for their own. */
export function AssessDraft({ disabled }: { disabled: boolean }) {
  const agent = useStudio((s) => s.live.agent)
  const projectId = useStudio((s) => s.projectId)
  const [open, setOpen] = useState(false)
  const [busy, setBusy] = useState(false)
  const [note, setNote] = useState<{ text: string; bad?: boolean } | null>(null)
  useEffect(() => {
    if (!note || note.bad) return
    const timer = setTimeout(() => setNote(null), 8000)
    return () => clearTimeout(timer)
  }, [note])
  if (!projectId) return null
  const ask = async () => {
    if (agent !== 'running' && agent !== 'idle') { setNote(null); setOpen(true); return }
    setBusy(true)
    try { await api.sendMessage(projectId, assessRequest()); setNote({ text: 'Asked. The answer appears in the chat.' }) }
    catch (e) { setNote({ text: errorText(e, 'The question wasn’t sent.'), bad: true }) }
    setBusy(false)
  }
  return (
    <>
      <button className="btn" disabled={disabled || busy} onClick={() => void ask()} title="Get an opinion: what is good, wrong or dangerous. Your draft stays as it is">Ask the AI to assess</button>
      {note && <span role={note.bad ? 'alert' : 'status'} className={note.bad ? 'text-bad' : 'text-good'}>{note.text}</span>}
      {open && <AskYourOwn text={assessRequest(projectId)} onClose={() => setOpen(false)} />}
    </>
  )
}

function AskYourOwn({ text, onClose }: { text: string; onClose: () => void }) {
  const shown = useRef(false)
  const field = useRef<HTMLTextAreaElement>(null)
  const [copied, setCopied] = useState<boolean | null>(null)
  const copy = async () => {
    try { await navigator.clipboard.writeText(text); setCopied(true) }
    catch { field.current?.select(); setCopied(false) }
  }
  return (
    <dialog ref={(d) => { if (d && !shown.current) { shown.current = true; d.showModal() } }} onClose={onClose} aria-labelledby="assess-title"
      className="m-auto w-full max-w-lg rounded border border-edge2 bg-panel p-5 text-ink backdrop:bg-black/60">
      <h2 id="assess-title" className="text-lg font-semibold">Ask your AI</h2>
      <p className="mt-1 text-sm text-soft">No built-in agent is running, and Forge can’t wake up an AI in another program. Paste this into the AI that you connected to Forge:</p>
      <textarea ref={field} readOnly rows={6} aria-label="Text to paste" className="field mt-3 text-sm" value={text} onFocus={(e) => e.currentTarget.select()} />
      <p className="mt-2 text-sm text-soft">If your program lists Forge’s prompts, <code>forge_assess_circuit</code> does the same.</p>
      <div className="mt-3 flex items-center gap-2">
        <button className="btn btn-main" onClick={() => void copy()}>Copy the text</button>
        <button className="btn" onClick={onClose}>Close</button>
        {copied !== null && <span role="status" className={`text-sm ${copied ? 'text-good' : 'text-soft'}`}>{copied ? <span className="flex items-center gap-1.5"><Icon name="check" />Copied</span> : 'Press Ctrl+C to copy the selected text'}</span>}
      </div>
    </dialog>
  )
}
