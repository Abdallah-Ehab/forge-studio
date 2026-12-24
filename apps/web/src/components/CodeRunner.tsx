import { useEffect, useMemo, useRef, useState } from 'react'
import { errorText } from '@/lib/api'
import type { Bench, Control } from '@/lib/bench'
import type { CodeFile, CodeRun } from '@/lib/code'
import { RunFrames } from '@/lib/frames'
import { prettyUnit } from '@/lib/units'
import { codePlayback } from '@/state/playback'
import { api, useStudio } from '@/state/studio'
import { useUi } from '@/state/ui'
import { Displays } from './Displays'
import { Transport } from './Transport'
import { SerialGraph } from './SerialGraph'
import { Icon } from './ui'

const HOLD = 0.3 // seconds that a button stays pressed
/** Supplies and loads are part of the circuit, and nobody turns them during a run. */
const NOT_BY_HAND = /\.(output_voltage|friction_torque|load_fraction)$/
const READS = /\bSerial\s*\.\s*(available|read|peek|parse|find|readString)/
const seconds = (value: number) => ({ value, unit: 's' })
const given = (text: string | undefined) => !!text?.trim()
/** A number as people type it, also with a comma. */
const num = (text: string | undefined) => (given(text) ? Number(text!.trim().replace(',', '.')) : NaN)

interface Reading { start?: string; then?: string; at?: string }
interface Text { text: string; at: string }

/** Runs the code together with the circuit, and says where to watch it. */
export function CodeRunner({ file, onClose }: { file: CodeFile; onClose: () => void }) {
  const projectId = useStudio((s) => s.projectId)
  const circuit = useStudio((s) => s.live.circuit)
  const [controls, setControls] = useState<Control[]>([])
  const [length, setLength] = useState('5')
  const [presses, setPresses] = useState<Record<string, string>>({})
  const [readings, setReadings] = useState<Record<string, Reading>>({})
  const [keys, setKeys] = useState<Record<string, { key?: string; at?: string }>>({})
  const [clock, setClock] = useState('')
  const [texts, setTexts] = useState<Text[]>([])
  const [busy, setBusy] = useState(false)
  const [done, setDone] = useState<{ text: string; out?: CodeRun; error?: string } | null>(null)
  const { bus_parts: parts } = file.board
  const wiring = parts.map((p) => p.ref).join()
  useEffect(() => {
    let gone = false
    // Buttons and switches of the circuit, to press during the run, and what its sensors measure.
    void api.callTool(projectId!, 'bench_open', {}).then((b) => {
      if (!gone) setControls((b as Bench).controls.filter((c) => c.kind !== 'pin' && !NOT_BY_HAND.test(c.id)))
    }, () => undefined)
    return () => { gone = true }
  }, [projectId, circuit, wiring])

  const buttons = controls.filter((c) => c.kind === 'button' || c.kind === 'switch')
  const sensors = controls.filter((c) => c.kind === 'slider')
  const keyed = controls.filter((c) => c.kind === 'keys')
  const clocks = parts.filter((p) => p.clock)
  const listens = READS.test(file.text)
  const sends = texts.length ? texts : listens ? [{ text: '', at: '' }] : []
  const result = useRef<HTMLDivElement>(null)
  useEffect(() => { result.current?.scrollIntoView({ block: 'start' }) }, [done])
  const total = Number(length)
  const inside = (at: number) => at > 0 && at < total
  const wanted = buttons.flatMap((c) => (given(presses[c.id]) ? [{ c, at: num(presses[c.id]) }] : []))
  const struck = keyed.flatMap((c) => (keys[c.id]?.key ? [{ c, key: keys[c.id]!.key!, at: num(keys[c.id]!.at) }] : []))
  const starts = sensors.flatMap((c) => (given(readings[c.id]?.start) ? [{ c, value: num(readings[c.id]!.start) }] : []))
  const later = sensors.flatMap((c) => {
    const r = readings[c.id]
    return given(r?.then) || given(r?.at) ? [{ c, value: num(r?.then), at: num(r?.at) }] : []
  })
  const typed = sends.filter((s) => s.text || given(s.at)).map((s) => ({ text: s.text, at: num(s.at) })).sort((a, b) => a.at - b.at)
  const beyond = [...starts, ...later].find(({ c, value }) => !(value >= c.minimum! && value <= c.maximum!))
  const wrong = !(total >= 0.01 && total <= 20) ? 'Choose a length from 0.01 to 20 seconds.'
    : [...wanted, ...struck].some(({ at }) => !inside(at)) ? `Press during the run, so between 0 and ${total} seconds.`
      : beyond ? `${beyond.c.ref} can measure from ${beyond.c.minimum} to ${beyond.c.maximum} ${prettyUnit(beyond.c.unit)}. Fill in both the value and the time for a change.`
        : later.some(({ at }) => !inside(at)) ? `Say when the sensor changes, between 0 and ${total} seconds.`
          : typed.some((t) => !t.text || !inside(t.at)) ? `Give each text for Serial a time between 0 and ${total} seconds.` : null

  const run = async () => {
    setBusy(true)
    setDone(null)
    const text = file.text
    const steps = wanted.flatMap(({ c, at }) => {
      const change = (value: boolean) => ({ control: c.id, value })
      const on = { t: at, change: change(!c.value) }
      return c.kind === 'button' && at + HOLD < total ? [on, { t: at + HOLD, change: change(!!c.value) }] : [on]
    })
    const strokes = struck.flatMap(({ c, key, at }) => [{ t: at, change: { control: c.id, value: key } }, ...(at + HOLD < total ? [{ t: at + HOLD, change: { control: c.id, value: '' } }] : [])])
    const all = [...steps, ...strokes, ...later.map(({ c, value, at }) => ({ t: at, change: { control: c.id, value } }))]
    const times = [...new Set(all.map((s) => s.t))].sort((a, b) => a - b)
    const args = {
      ref: file.board.ref, length: seconds(total),
      before: starts.map(({ c, value }) => ({ control: c.id, value })),
      moments: times.map((t) => ({ at: seconds(t), changes: all.filter((s) => s.t === t).map((s) => s.change) })),
      // With a line end, as the Serial Monitor sends it.
      serial_input: typed.map((t) => ({ at: seconds(t.at), text: `${t.text}\n` })),
      ...(clocks.length && clock ? { clock } : {}),
    }
    try {
      if (file.state.kind === 'new') file.edit(text) // an untouched starter isn't in the project yet
      await file.flush()
      setDone({ text, out: (await api.callTool(projectId!, 'firmware_run', args)) as CodeRun })
    } catch (e) { setDone({ text, error: errorText(e, 'The code couldn’t run.') }) }
    setBusy(false)
  }
  const watch = () => useUi.getState().set({ tab: 'circuit', circuitMode: 'runs', spiceRun: done!.out!.run.id })
  const out = done?.out
  const read = (id: string, change: Reading) => setReadings({ ...readings, [id]: { ...readings[id], ...change } })
  const send = (i: number, change: Partial<Text>) => setTexts(sends.map((s, k) => (k === i ? { ...s, ...change } : s)))
  return (
    <section aria-label="Run the code" data-testid="code-run" className="max-h-[62%] shrink-0 overflow-y-auto border-b border-edge bg-panel px-3 py-2 text-sm">
      <form className="grid gap-2" onSubmit={(e) => { e.preventDefault(); if (!wrong && !busy) void run() }}>
        <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
          <label className="flex items-center gap-1.5">Run for<input className="field w-16 py-1" inputMode="decimal" value={length} onChange={(e) => setLength(e.target.value)} />seconds</label>
          {buttons.map((c) => (
            <label key={c.id} className="flex items-center gap-1.5">{c.kind === 'button' ? 'Press' : 'Switch'} {c.ref}{c.id.endsWith('.active') ? '' : ` ${c.label.toLowerCase()}`} at
              <input className="field w-16 py-1" inputMode="decimal" placeholder="never" value={presses[c.id] ?? ''} onChange={(e) => setPresses({ ...presses, [c.id]: e.target.value })} />{presses[c.id]?.trim() && 's'}</label>
          ))}
          {keyed.map((c) => (
            <label key={c.id} className="flex items-center gap-1.5">Press
              <select className="field w-auto py-1" aria-label={`${c.ref} ${c.label}`} value={keys[c.id]?.key ?? ''} onChange={(e) => setKeys({ ...keys, [c.id]: { at: '1', ...keys[c.id], key: e.target.value } })}>
                <option value="">no key</option>{c.keys?.map((k) => <option key={k}>{k}</option>)}</select>on {c.ref}
              {keys[c.id]?.key && <>at<input className="field w-14 py-1" inputMode="decimal" aria-label={`${c.ref} ${c.label} at`} value={keys[c.id]?.at ?? ''} onChange={(e) => setKeys({ ...keys, [c.id]: { ...keys[c.id], at: e.target.value } })} />s</>}</label>
          ))}
          {!sends.length && <button type="button" className="btn" onClick={() => setTexts([{ text: '', at: '' }])}>Send text to Serial…</button>}
          <button className="btn btn-main" disabled={busy || !!wrong}><Icon name="play" />{busy ? 'Running…' : 'Start'}</button>
          <button type="button" className="btn ml-auto" onClick={onClose}>Close</button>
        </div>
        {(sensors.length > 0 || clocks.length > 0) && (
          <fieldset className="flex flex-wrap items-center gap-x-6 gap-y-2"><legend className="mb-1 text-soft">Sensors and knobs</legend>
            {sensors.map((c) => {
              const name = `${c.ref} ${c.label}`
              const unit = prettyUnit(c.unit)
              const field = 'field w-18 py-1'
              return (
                <span key={c.id} className="flex items-center gap-1.5"><span><b className="font-semibold">{c.ref}</b> {c.label}</span>
                  <input className={field} aria-label={`${name} at the start`} inputMode="text" placeholder={String(Number((c.value as number).toPrecision(4)))} value={readings[c.id]?.start ?? ''} onChange={(e) => read(c.id, { start: e.target.value })} />{unit}, then
                  <input className={field} aria-label={`${name} later`} placeholder="the same" value={readings[c.id]?.then ?? ''} onChange={(e) => read(c.id, { then: e.target.value })} />
                  {(given(readings[c.id]?.then) || given(readings[c.id]?.at)) && <>{unit} from<input className="field w-14 py-1" aria-label={`${name} changes at`} value={readings[c.id]?.at ?? ''} onChange={(e) => read(c.id, { at: e.target.value })} />s</>}
                </span>
              )
            })}
            {clocks.map((p) => (
              <label key={p.ref} className="flex items-center gap-1.5"><b className="font-semibold">{p.ref}</b> starts at
                <input type="datetime-local" step={1} className="field w-auto py-1" value={clock} onChange={(e) => setClock(e.target.value)} />{!clock && <span className="text-soft">Never set, so it begins in 2000</span>}</label>
            ))}
          </fieldset>
        )}
        {sends.length > 0 && (
          <fieldset className="flex flex-wrap items-center gap-x-6 gap-y-2"><legend className="mb-1 text-soft">Text to send to Serial, with a line end</legend>
            {sends.map((s, i) => (
              <span key={i} className="flex items-center gap-1.5">Send
                <input className="field w-36 py-1 font-code" aria-label={`Text ${i + 1} for Serial`} value={s.text} maxLength={500} onChange={(e) => send(i, { text: e.target.value })} />at
                <input className="field w-14 py-1" aria-label={`Text ${i + 1} is sent at`} inputMode="decimal" value={s.at} onChange={(e) => send(i, { at: e.target.value })} />s
                {(sends.length > 1 || !listens) && <button type="button" className="px-1 text-dim hover:text-ink" aria-label={`Remove text ${i + 1}`} onClick={() => setTexts(sends.filter((_, k) => k !== i))}>×</button>}
              </span>
            ))}
            {sends.length < 20 && <button type="button" className="btn" onClick={() => setTexts([...sends, { text: '', at: '' }])}>Another text</button>}
          </fieldset>
        )}
      </form>
      {wrong && <p role="alert" className="mt-1.5 text-bad">{wrong}</p>}
      {busy && <p role="status" className="mt-1.5 text-soft">The code runs in an imitation of the Arduino’s chip, with your circuit around it. This can take longer than the run itself.</p>}
      {done?.error && <p role="alert" className="mt-1.5 text-bad">{done.error}</p>}
      {out && (
        <div ref={result} className="mt-2 grid gap-1.5">
          <p role="status" className="flex flex-wrap items-center gap-x-3 gap-y-1"><span className="font-semibold text-good">It ran for {Number(out.seconds.toPrecision(3))} s.</span>
            <button className="btn" onClick={watch}>Watch it in the circuit</button>
            {done!.text !== file.text && <span className="text-soft">You’ve changed the code since.</span>}</p>
          {out.notes.map((n) => <p key={n} className="text-warn">{n}</p>)}
          {out.parts.length > 0 && (
            <ul data-testid="bus-parts" className="grid gap-0.5">
              {out.parts.map((p) => (
                <li key={p.ref} className="flex gap-2"><Icon name={p.answered ? 'check' : 'warn'} className={`mt-0.5 ${p.answered ? 'text-good' : 'text-warn'}`} />
                  <span><b className="font-semibold">{p.ref}</b> <span className="text-soft">{p.name}{!p.answered && ' didn’t answer'}:</span> {p.message}</span></li>
              ))}
            </ul>
          )}
          <div className="flex flex-wrap items-start gap-x-6 gap-y-2">
            {out.images.length > 0 && <Watch out={out} />}
            {out.serial && <div className="min-w-52 flex-1"><h2 className="text-soft">What it printed with Serial</h2>
              <pre className={`mt-1 overflow-auto rounded border border-edge bg-screen px-2 py-1 font-code whitespace-pre-wrap ${out.images.length ? 'max-h-56' : 'max-h-40'}`} data-testid="serial">{out.serial}</pre><div className="mt-1.5 empty:hidden"><SerialGraph text={`${out.serial}\n`} /></div></div>}
          </div>
        </div>
      )}
    </section>
  )
}

/** The displays of the run in real time, with the usual buttons to stop, go back and slow down. */
function Watch({ out }: { out: CodeRun }) {
  const time = useMemo(() => {
    const frames = new RunFrames(out.run.id, 'code', [], 0, 1 / 60) // no signals, only its length
    frames.count = Math.round(out.seconds * 60) + 1
    return frames
  }, [out])
  useEffect(() => {
    codePlayback.setRun(time)
    return () => codePlayback.pause()
  }, [time])
  return (
    <div data-testid="displays" className="@container max-w-full flex-1 basis-150 overflow-hidden rounded border border-edge">
      <Displays runId={out.run.id} playback={codePlayback} className="justify-center p-3" />
      <Transport playback={codePlayback} />
    </div>
  )
}
