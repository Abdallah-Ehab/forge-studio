import { useEffect, useRef, useState } from 'react'
import { errorText } from '@/lib/api'
import { api } from '@/state/studio'
import { SerialGraph } from './SerialGraph'

const KEPT = 20_000 // characters on the page

/** What a real board prints, and a line to answer it. The port is free again when this disappears. */
export function BoardMonitor({ projectId, boardRef, port }: { projectId: string; boardRef: string; port: string }) {
  const [text, setText] = useState('')
  const [speed, setSpeed] = useState<number | null>(null) // null: the one that the code sets
  const [open, setOpen] = useState<{ speed: number; speeds: number[]; note: string | null } | null>(null)
  const [ended, setEnded] = useState<string | null>(null)
  const [again, setAgain] = useState(0)
  const [line, setLine] = useState('')
  const waiting = useRef('')
  const out = useRef<HTMLPreElement>(null)

  useEffect(() => {
    let gone = false
    let session: string | null = null
    const close = () => { if (session) void api.callTool(projectId, 'firmware_monitor_close', { session_id: session }, true).catch(() => undefined) }
    setEnded(null)
    setOpen(null)
    const follow = async () => {
      try {
        const made = (await api.callTool(projectId, 'firmware_monitor_open', { ref: boardRef, port, speed })) as { session_id: string; speed: number; speeds: number[]; note: string | null }
        session = made.session_id
        if (gone) return close()
        setOpen(made)
        while (!gone) {
          const send = waiting.current
          waiting.current = ''
          const got = (await api.callTool(projectId, 'firmware_monitor_read', { session_id: session, send: send || null })) as { text: string; ended: string | null }
          if (gone) return
          if (got.text) setText((old) => (old + got.text).slice(-KEPT))
          if (got.ended) { setEnded(got.ended === 'stopped' ? 'Reading has stopped.' : got.ended); return }
        }
      } catch (e) { if (!gone) setEnded(errorText(e, 'The board couldn’t be read.')); close() }
    }
    void follow()
    window.addEventListener('pagehide', close)
    return () => { gone = true; window.removeEventListener('pagehide', close); close() }
  }, [projectId, boardRef, port, speed, again])
  useEffect(() => { if (out.current) out.current.scrollTop = out.current.scrollHeight }, [text])

  return (
    <section aria-label="What the board prints" className="mt-2 grid gap-1.5">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <h3 className="font-semibold">What the board prints</h3>
        {open && (
          <label className="flex items-center gap-1.5 text-soft">Speed
            <select className="field w-auto" value={open.speed} onChange={(e) => setSpeed(Number(e.target.value))}>{open.speeds.map((s) => <option key={s}>{s}</option>)}</select>
          </label>
        )}
        <button className="btn ml-auto" disabled={!text} onClick={() => setText('')}>Clear</button>
      </div>
      <div className="flex flex-wrap items-start gap-3">
        <pre ref={out} data-testid="board-serial" className="screen h-32 min-w-64 flex-1 overflow-auto rounded border border-edge p-2 text-xs whitespace-pre-wrap">{text || <span className="text-dim">Nothing yet. The code can print with Serial.println.</span>}</pre>
        <div className="min-w-64 flex-1 empty:hidden"><SerialGraph text={text} /></div>
      </div>
      {open?.note && <p className="text-warn">{open.note}</p>}
      {/[\uFFFD]{3}/.test(text) && <p className="text-warn">Is it unreadable? Then choose the speed that the code has in Serial.begin.</p>}
      {ended ? <p role="alert" className="flex items-center gap-3">{ended} <button className="btn" onClick={() => setAgain((n) => n + 1)}>Read again</button></p> : (
        <form className="flex gap-1.5" onSubmit={(e) => { e.preventDefault(); if (line) { waiting.current += `${line}\n`; setLine('') } }}>
          <input className="field" aria-label="Text for the board" placeholder="Send text to the board" value={line} maxLength={200} onChange={(e) => setLine(e.target.value)} />
          <button className="btn" disabled={!line || !open}>Send</button>
        </form>
      )}
    </section>
  )
}
