import { useEffect, useRef, useState } from 'react'
import type { CodeState } from '@/lib/livecode'
import { benchPlayback, type Playback } from '@/state/playback'
import { Screen } from './Displays'
import { SerialGraph } from './SerialGraph'
import { Icon } from './ui'

/** What the running code shows and says: displays, parts that don't answer, and Serial in both directions. */
export function LiveCodePanel({ state, send, playback = benchPlayback }: { state: CodeState; send: (text: string) => void; playback?: Playback }) {
  const [text, setText] = useState('')
  const out = useRef<HTMLPreElement>(null)
  useEffect(() => { if (out.current) out.current.scrollTop = out.current.scrollHeight }, [state.serial])
  const silent = state.parts.filter((p) => !p.answered)
  return (
    <section aria-label="Running code" className="grid grid-cols-[minmax(0,1fr)] gap-3 border-b border-edge p-3 text-sm">
      <p className="flex items-center gap-2"><span className="busy size-2.5 rounded-full bg-live" /><span className="font-semibold">The code of {state.ref} is running</span>
        {state.speed < 0.9 && <span className="ml-auto text-soft" title="Fast signals such as analogWrite take long to calculate">{Math.max(1, Math.round(state.speed * 100))} % of real time</span>}</p>
      {state.displays.map((d) => <Screen key={d.ref} d={d} playback={playback} />)}
      {silent.map((p) => <p key={p.ref} className="flex gap-1.5"><Icon name="warn" className="mt-0.5 shrink-0 text-warn" /><span><b className="font-semibold">{p.ref}</b> {p.message}</span></p>)}
      <div>
        <h3 className="text-soft">Serial</h3>
        <pre ref={out} data-testid="live-serial" className="screen mt-1 h-28 overflow-auto rounded border border-edge p-2 text-xs whitespace-pre-wrap">{state.serial || <span className="text-dim">Nothing yet. The code can print with Serial.println.</span>}</pre>
        <div className="mt-1.5 empty:hidden"><SerialGraph text={state.serial} /></div>
        <form className="mt-1.5 flex gap-1.5" onSubmit={(e) => { e.preventDefault(); if (text) { send(`${text}\n`); setText('') } }}>
          <input className="field" aria-label="Text for the code" placeholder="Send text to the code" value={text} maxLength={200} onChange={(e) => setText(e.target.value)} />
          <button className="btn" disabled={!text}>Send</button>
        </form>
      </div>
    </section>
  )
}
