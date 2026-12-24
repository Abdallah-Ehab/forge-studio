import { useCallback, useEffect, useReducer, useRef, useState } from 'react'
import { CodeEditor, type EditorHandle } from '@/components/CodeEditor'
import { CodeRunner } from '@/components/CodeRunner'
import { CodeUploader } from '@/components/CodeUploader'
import { Divider, usePaneSize } from '@/components/Panes'
import { Empty, Icon, Segmented } from '@/components/ui'
import { errorText } from '@/lib/api'
import { CodeFile, type BoardCode, type CodeCheck, type CodeProblem, type MissingLibrary } from '@/lib/code'
import { useUi } from '@/state/ui'
import { api, useStudio } from '@/state/studio'

/** Files that are open or still being saved, so that coming back to the tab can't show an older version. */
const files = new Map<string, CodeFile>()

function useFiles(projectId: string) {
  const [open, setOpen] = useState<CodeFile[] | null>(null)
  const [error, setError] = useState<string | null>(null)
  const circuit = useStudio((s) => s.live.circuit)
  const fresh = useStudio((s) => s.live.fresh)
  const news = Object.entries(fresh).flatMap(([k, at]) => (k === 'draft' || k.startsWith('code:') ? [`${k}${at}`] : [])).join()
  const latest = useRef(0)
  const load = useCallback(async () => {
    const turn = ++latest.current
    try {
      await Promise.all([...files].map(([key, f]) => (key.startsWith(`${projectId}/`) ? f.flush() : undefined)))
      const { boards } = (await api.callTool(projectId, 'firmware_get', {})) as { boards: BoardCode[] }
      if (turn !== latest.current) return
      setOpen(boards.map((b) => {
        const key = `${projectId}/${b.ref}`
        const old = files.get(key)
        if (old) { old.arrive(b); return old }
        const file = new CodeFile(api, projectId, b)
        files.set(key, file)
        return file
      }))
      setError(null)
    } catch (e) { if (turn === latest.current) setError(errorText(e, 'The code couldn’t be read.')) }
  }, [projectId])
  useEffect(() => { void load() }, [load, circuit, news])
  useEffect(() => {
    const save = () => { for (const f of files.values()) void f.flush() }
    const hidden = () => { if (document.hidden) save() }
    document.addEventListener('visibilitychange', hidden)
    return () => { latest.current = -1; document.removeEventListener('visibilitychange', hidden); save() }
  }, [])
  return { open, error, load }
}

export default function CodeView() {
  const projectId = useStudio((s) => s.projectId)
  return projectId ? <Boards key={projectId} projectId={projectId} /> : null
}

function Boards({ projectId }: { projectId: string }) {
  const { open, error, load } = useFiles(projectId)
  const [chosen, setChosen] = useState<string | null>(null)
  if (error && !open) return <Empty title="The code can’t be shown">{error} <button className="btn mt-3" onClick={() => void load()}>Try again</button></Empty>
  if (!open) return <p className="p-8 text-soft">Loading…</p>
  const file = open.find((f) => f.board.ref === chosen) ?? open[0]
  if (!file) return <Empty title="No microcontroller yet">Code runs on a microcontroller, such as an Arduino. Add one in the Circuit tab under “Add parts”, and its code will appear here.</Empty>
  return <Editor key={file.board.ref} file={file} choice={open.length > 1 && <Segmented label="Board" value={file.board.ref} onChange={setChosen} options={open.map((f) => ({ value: f.board.ref, label: f.board.ref }))} />} />
}

function Editor({ file, choice }: { file: CodeFile; choice: React.ReactNode }) {
  const [, redraw] = useReducer((n: number) => n + 1, 0)
  const width = usePaneSize('pins')
  const editor = useRef<EditorHandle>(null)
  useEffect(() => { file.onChange = redraw; redraw(); return () => { file.onChange = () => undefined } }, [file])
  const { board, state } = file
  const projectId = useStudio((s) => s.projectId)
  const [busy, setBusy] = useState(false)
  // For one text only: after a change, the old answer says nothing about the new code.
  const [found, setFound] = useState<{ text: string; check?: CodeCheck; error?: string } | null>(null)
  const shown = found?.text === file.text ? found : null
  const saved = state.kind !== 'conflict' && state.kind !== 'failed'
  const [panel, setPanel] = useState<'run' | 'upload' | null>(null)
  const flip = (p: 'run' | 'upload') => setPanel(panel === p ? null : p)
  const check = async () => {
    setBusy(true)
    const text = file.text
    try {
      if (state.kind === 'new') file.edit(text) // an untouched starter isn't in the project yet
      await file.flush()
      const out = (await api.callTool(projectId!, 'firmware_check', { ref: board.ref })) as { check: CodeCheck }
      setFound({ text, check: out.check })
    } catch (e) { setFound({ text, error: errorText(e, 'The code couldn’t be checked.') }) }
    setBusy(false)
  }
  const download = async () => {
    await file.flush()
    const link = document.createElement('a')
    link.href = URL.createObjectURL(new Blob([file.text], { type: 'text/plain' }))
    link.download = `${board.ref}.ino`
    link.click()
    setTimeout(() => URL.revokeObjectURL(link.href), 1000)
  }
  return (
    <div className="flex h-full flex-col">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2 border-b border-edge bg-panel px-3 py-1.5 text-sm">
        {choice}
        <span><span className="font-semibold">{board.ref}</span> <span className="text-soft">{board.name}</span></span>
        <span role="status" data-testid="save-state" className={state.kind === 'failed' || state.kind === 'conflict' ? 'text-bad' : 'text-soft'}>
          {{ saved: 'Saved', waiting: 'Saving…', new: 'Not saved yet', failed: 'Not saved', conflict: 'Not saved' }[state.kind]}
        </span>
        <span className="ml-auto" />
        {board.can_check && <button className="btn" disabled={busy || !saved} onClick={() => void check()}><Icon name="check" />{busy ? 'Checking…' : 'Check code'}</button>}
        {board.can_check && <button className="btn" aria-expanded={panel === 'run'} disabled={!saved} onClick={() => flip('run')}><Icon name="play" />Run code</button>}
        {board.can_check && board.in_circuit && <button className="btn" disabled={!saved} title="Watch it in the circuit, and press buttons while it runs" onClick={() => useUi.getState().set({ tab: 'circuit', circuitMode: 'edit', liveCode: board.ref })}><Icon name="loop" />Run live</button>}
        {board.can_check && board.in_circuit && <button className="btn" aria-expanded={panel === 'upload'} disabled={!saved} title="Put it on a real board with a USB cable" onClick={() => flip('upload')}><Icon name="upload" />Upload</button>}
        <button className="btn" onClick={() => void download()}><Icon name="download" />Download sketch</button>
      </div>
      {!board.in_circuit && <Note>{board.ref} isn’t in the circuit any more. Its code is kept. To remove it, delete all the text.</Note>}
      {state.kind === 'new' && <Note>This is a starting point, made from your circuit. It’s saved as soon as you change it.</Note>}
      {state.kind === 'failed' && <Note bad>{state.why} <button className="btn ml-2" onClick={() => void file.flush()}>Save again</button></Note>}
      {state.kind === 'conflict' && (
        <Note bad>This code was also changed by the agent or in another window. Which version do you want?
          <span className="ml-3 inline-flex gap-2">
            <button className="btn" onClick={() => void file.keepMine(state.theirs)}>Keep mine</button>
            <button className="btn" onClick={() => file.take(state.theirs)}>Use the other one</button>
          </span>
        </Note>
      )}
      {shown?.error && <Note bad>{shown.error}</Note>}
      {shown?.check && <Result check={shown.check} goTo={(p) => editor.current?.goTo(p.line!, p.column ?? 1)} />}
      {panel === 'run' && <CodeRunner file={file} onClose={() => setPanel(null)} />}
      {panel === 'upload' && <CodeUploader file={file} onClose={() => setPanel(null)} />}
      <div className="flex min-h-0 flex-1">
        <div className="min-w-0 flex-1"><CodeEditor ref={editor} text={file.text} label={`Code of ${board.ref}`} onChange={(text) => file.edit(text)} /></div>
        <Divider id="pins" label="Width of the pin list" axis="x" sizes="after" min={170} rest={300} />
        <aside aria-label="Pins" className="w-64 max-w-[45%] shrink-0 overflow-y-auto bg-panel p-3 text-sm" style={{ width }}>
          <h2 className="font-semibold">Connected pins</h2>
          {board.pins.length ? <p className="mt-0.5 text-soft">Click one to put its number in the code.</p>
            : <p className="mt-0.5 text-soft">None yet. Connect a pin of {board.ref} in the Circuit tab.</p>}
          <ul className="mt-2 grid gap-1">
            {board.pins.map((p) => (
              <li key={p.pin}>
                <button onClick={() => editor.current?.insert(p.in_code)} aria-label={`Insert pin ${p.in_code}`} className="flex w-full gap-3 rounded border border-transparent px-1.5 py-1 text-left hover:border-edge2 hover:bg-raised">
                  <span className="w-7 shrink-0 text-right font-read text-beam">{p.in_code}</span>
                  <span className="min-w-0 break-words">{p.connected_to.join(', ') || p.net}
                    <span className="block text-xs text-dim">{p.pin} on the board{p.input_only && ', input only'}</span></span>
                </button>
              </li>
            ))}
          </ul>
          {board.bus_parts.length > 0 && (
            <section aria-label="Displays and sensors" className="mt-5"><h2 className="font-semibold">Displays, sensors and modules</h2>
              <ul className="mt-1 grid gap-1.5">
                {board.bus_parts.map((p) => (
                  <li key={p.ref} className="break-words"><b className="font-semibold">{p.ref}</b> {p.name}{p.address && <span className="font-read text-beam"> {p.address}</span>}
                    {p.problem && <span className="block text-warn">It doesn’t work yet. {p.problem}</span>}</li>
                ))}
              </ul>
            </section>
          )}
          <h2 className="mt-5 font-semibold">Try it on a real board</h2>
          <p className="mt-0.5 text-soft">{board.can_check ? 'Run code shows what it does in your circuit. For the real thing, connect the board with a USB cable and press Upload.'
            : <>Forge can’t run code for this board yet. Open the sketch in the Arduino IDE{board.ide_name && <>, choose the board <span className="text-ink">{board.ide_name}</span></>} and upload it.</>}</p>
        </aside>
      </div>
    </div>
  )
}

const share = (used: number, max: number) => `${Math.max(1, Math.round((100 * used) / max))}%`

function Result({ check, goTo }: { check: CodeCheck; goTo: (p: CodeProblem) => void }) {
  const errors = check.problems.filter((p) => p.severity === 'error').length
  return (
    <section aria-label="Result of the check" data-testid="code-check" className={`max-h-[35%] shrink-0 overflow-y-auto border-b bg-panel px-3 py-2 text-sm ${check.ok ? 'border-edge' : 'border-bad'}`}>
      <p role="status">
        {check.ok ? <><span className="font-semibold text-good">No mistakes that stop it.</span> <span className="text-soft">The board would accept this code. Whether it does what you want, only running it shows.</span></>
          : <span className="font-semibold text-bad">{errors === 1 ? 'One mistake stops this code' : `${errors} mistakes stop this code`}</span>}
      </p>
      {check.ok && check.program_used !== null && check.program_max && check.memory_used !== null && check.memory_max && (
        <p className="mt-0.5 text-soft">It fills {share(check.program_used, check.program_max)} of the board’s program memory and {share(check.memory_used, check.memory_max)} of its working memory.</p>
      )}
      <Missing found={check.missing} />
      <ul className="mt-1 grid gap-0.5">
        {check.problems.map((p, i) => (
          <li key={i} className="flex gap-2">
            <span className={`w-16 shrink-0 ${p.severity === 'error' ? 'text-bad' : 'text-warn'}`}>{p.severity === 'error' ? 'Mistake' : 'Warning'}</span>
            {p.line !== null ? <button className="shrink-0 text-beam underline underline-offset-3" onClick={() => goTo(p)}>Line {p.line}</button> : p.file && <span className="shrink-0 text-soft">In {p.file}</span>}
            <span className="min-w-0 font-code break-words whitespace-pre-wrap">{p.message}</span>
          </li>
        ))}
      </ul>
    </section>
  )
}

/** Libraries that aren't installed yet, with one command for all of them. */
function Missing({ found }: { found: MissingLibrary[] }) {
  const [copied, setCopied] = useState(false)
  const names = found.flatMap((m) => m.library ?? [])
  const command = `arduino-cli lib install ${names.map((n) => `"${n}"`).join(' ')}`
  const copy = async () => {
    try { await navigator.clipboard.writeText(command); setCopied(true) } catch { setCopied(false) }
  }
  return (
    <>
      {names.length > 0 && (
        <div data-testid="missing-libraries" className="mt-1.5 rounded border border-edge2 bg-raised px-2.5 py-2">
          <p>This code needs {names.length === 1 ? 'a library that isn’t' : `${names.length} libraries that aren’t`} on this computer: <b className="font-semibold">{names.join(', ')}</b>.
            {' '}Forge doesn’t download anything by itself. Type this in a terminal, once, and then check the code again:</p>
          <p className="mt-1.5 flex flex-wrap items-center gap-2"><code className="min-w-0 font-code break-words text-beam select-all">{command}</code>
            <button className="btn" onClick={() => void copy()}>{copied ? 'Copied' : 'Copy'}</button></p>
        </div>
      )}
      {found.filter((m) => m.library === null).map((m) => <p key={m.header} className="mt-1 text-soft">{m.help}</p>)}
    </>
  )
}

const Note = ({ bad, children }: { bad?: boolean; children: React.ReactNode }) => (
  <div role={bad ? 'alert' : undefined} className={`border-b px-3 py-2 text-sm ${bad ? 'border-bad' : 'border-edge text-soft'} bg-panel`}>{children}</div>
)
