import { useCallback, useEffect, useState } from 'react'
import { errorText } from '@/lib/api'
import type { CodeFile, ConnectedBoard } from '@/lib/code'
import { api, useStudio } from '@/state/studio'
import { BoardMonitor } from './BoardMonitor'
import { Icon } from './ui'

/** Puts the code on a real board that hangs on a USB cable. Only a person can start this. */
export function CodeUploader({ file, onClose }: { file: CodeFile; onClose: () => void }) {
  const projectId = useStudio((s) => s.projectId)
  const [boards, setBoards] = useState<ConnectedBoard[] | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [port, setPort] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [reading, setReading] = useState(false)
  // For one text only: after a change, another program is on the board than the one in the editor.
  const [done, setDone] = useState<{ text: string; message?: string; error?: string } | null>(null)

  const look = useCallback(async () => {
    setBoards(null)
    setError(null)
    try { setBoards(((await api.callTool(projectId!, 'firmware_ports', {})) as { boards: ConnectedBoard[] }).boards) }
    catch (e) { setError(errorText(e, 'Forge couldn’t look for boards.')) }
  }, [projectId])
  useEffect(() => { void look() }, [look])

  const chosen = boards?.find((b) => b.port === port) ?? boards?.find((b) => !b.problem) ?? boards?.[0]
  const upload = async () => {
    if (!chosen) return
    setBusy(true)
    setReading(false) // the port can only do one thing at a time
    setDone(null)
    const text = file.text
    try {
      if (file.state.kind === 'new') file.edit(text) // an untouched starter isn't in the project yet
      await file.flush()
      const out = (await api.callTool(projectId!, 'firmware_upload', { ref: file.board.ref, port: chosen.port, revision: file.saved })) as { message: string }
      setDone({ text, message: out.message })
      setReading(/\bSerial\s*\.\s*print/.test(text))
    } catch (e) { setDone({ text, error: errorText(e, 'The upload didn’t work.') }) }
    setBusy(false)
  }
  const shown = done?.text === file.text ? done : null
  return (
    <section aria-label="Upload to a real board" data-testid="uploader" className="max-h-[60%] shrink-0 overflow-y-auto border-b border-edge bg-panel px-3 py-2 text-sm">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
        <h2 className="font-semibold">Upload to a real {file.board.ide_name ?? 'board'}</h2>
        {boards && boards.length > 0 && (
          <label className="flex items-center gap-2">Board
            <select className="field w-auto" value={chosen?.port} disabled={busy || reading} onChange={(e) => { setPort(e.target.value); setDone(null) }}>
              {boards.map((b) => <option key={b.port} value={b.port}>{b.name ?? 'Unknown board'}, {b.port}</option>)}
            </select>
          </label>
        )}
        {chosen && <button className="btn btn-main" disabled={busy || !!chosen.problem} onClick={() => void upload()}><Icon name="upload" />{busy ? 'Uploading…' : 'Upload'}</button>}
        {chosen && !chosen.problem && <button className="btn" aria-pressed={reading} disabled={busy} onClick={() => setReading(!reading)}>{reading ? 'Stop reading' : 'Show what it prints'}</button>}
        <button className="btn" disabled={busy || reading || (!boards && !error)} onClick={() => void look()}>Look again</button>
        <button className="btn ml-auto" disabled={busy} onClick={onClose}>Close</button>
      </div>
      <div role="status" className="mt-1.5">
        {!boards && !error && <p className="text-soft">Looking for boards…</p>}
        {boards?.length === 0 && <p>No board found. Connect it with a USB cable, then look again. Some cables only charge, so try another one if it stays away.</p>}
        {busy && <p className="text-soft">Keep the cable connected. This can take half a minute.</p>}
        {shown?.message && <p className="font-semibold text-good">{shown.message}</p>}
      </div>
      {(error ?? chosen?.problem ?? shown?.error) && <p role="alert" className="mt-1.5 text-bad select-text">{error ?? chosen?.problem ?? shown?.error}</p>}
      {chosen && !chosen.problem && !shown && !busy && !reading && (
        <p className="mt-1.5 text-soft">This replaces the program on the board, and the new one starts at once.
          {!chosen.name && ` This board doesn’t say what it is, so check that it is an ${file.board.ide_name}.`}
          {' '}If motors hang on it, take their power away for the first try.</p>
      )}
      {reading && chosen && <BoardMonitor projectId={projectId!} boardRef={file.board.ref} port={chosen.port} />}
    </section>
  )
}
