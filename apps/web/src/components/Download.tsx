import { useRef, useState } from 'react'
import { errorText, fileUrl } from '@/lib/api'
import { api, useStudio } from '@/state/studio'
import { Icon } from './ui'

const CONTENTS = [
  { id: 'print', label: '3D printing', hint: 'One STL file for each printed part' },
  { id: 'cad', label: 'CAD', hint: 'STEP files of every part, and the whole assembly' },
  { id: 'circuit', label: 'Circuit', hint: 'A KiCad project' },
  { id: 'board', label: 'Circuit board', hint: 'Files for a board maker and drawings to print, if you made a board' },
  { id: 'code', label: 'Code', hint: 'The program of each microcontroller, for the Arduino IDE' },
  { id: 'parts_list', label: 'Parts list', hint: 'What to buy and what to make, as a spreadsheet' },
  { id: 'guide', label: 'Build guide', hint: 'How to build it step by step, as a page to print, with your breadboard plan' },
] as const
type Content = (typeof CONTENTS)[number]['id']

/** Forge makes the files itself, so this works with any AI model, or none. */
export function Download() {
  const ready = useStudio((s) => s.live.partOrder.length > 0 || s.live.circuit.components.length > 0 || s.live.code.length > 0)
  const [open, setOpen] = useState(false)
  return (
    <>
      <button className="btn" disabled={!ready} title={ready ? undefined : 'There is nothing to download until the design has a circuit or a part'} onClick={() => setOpen(true)}>
        <Icon name="download" />Download files
      </button>
      {open && <Dialog onClose={() => setOpen(false)} />}
    </>
  )
}

function Dialog({ onClose }: { onClose: () => void }) {
  const projectId = useStudio((s) => s.projectId)
  const [chosen, setChosen] = useState<ReadonlySet<Content>>(new Set(CONTENTS.map((c) => c.id)))
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [done, setDone] = useState<{ path: string; notes: string[] } | null>(null)
  const opened = useRef(false)
  const toggle = (id: Content) => {
    const next = new Set(chosen)
    if (!next.delete(id)) next.add(id)
    setChosen(next)
    setDone(null)
  }
  const submit = async () => {
    setBusy(true)
    setError(null)
    setDone(null)
    try {
      const contents = CONTENTS.map((c) => c.id).filter((id) => chosen.has(id))
      const out = (await api.callTool(projectId!, 'outputs_export', { contents })) as { path: string; notes: string[] }
      const link = document.createElement('a')
      link.href = fileUrl(projectId!, out.path)
      link.download = out.path.split('/').pop()!
      link.click()
      setDone(out)
    } catch (e) { setError(errorText(e, 'The files weren’t made.')) }
    setBusy(false)
  }
  return (
    <dialog ref={(d) => { if (d && !opened.current) { opened.current = true; d.showModal() } }} onClose={onClose} aria-labelledby="download-title"
      className="m-auto w-full max-w-md rounded border border-edge2 bg-panel p-5 text-ink backdrop:bg-black/60">
      <form onSubmit={(e) => { e.preventDefault(); void submit() }}>
        <h2 id="download-title" className="text-lg font-semibold">Download files</h2>
        <p className="mt-1 text-sm text-soft">You get one ZIP of the design as it is now.</p>
        <div className="mt-3 grid gap-2">
          {CONTENTS.map((c) => (
            <label key={c.id} className="flex items-start gap-2.5">
              <input type="checkbox" className="mt-1 accent-beam" checked={chosen.has(c.id)} disabled={busy} onChange={() => toggle(c.id)} />
              <span>{c.label}<span className="block text-sm text-soft">{c.hint}</span></span>
            </label>
          ))}
        </div>
        {error && <p role="alert" className="mt-3 text-sm text-bad">{error}</p>}
        {done && <div role="status" className="mt-3 text-sm"><p className="text-good">The download has started.</p>{done.notes.map((n) => <p key={n} className="mt-1 text-soft">{n}</p>)}</div>}
        <div className="mt-4 flex gap-2">
          <button className="btn btn-main" disabled={busy || !chosen.size}>{busy ? 'Making the files…' : 'Download'}</button>
          <button type="button" className="btn" onClick={onClose}>Close</button>
        </div>
      </form>
    </dialog>
  )
}
