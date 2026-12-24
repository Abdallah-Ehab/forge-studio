import { useEffect, useRef } from 'react'
import { markerTime } from '@/lib/markers'
import { saveFile, toCsv } from '@/lib/save'
import { si } from '@/lib/units'
import type { Playback } from '@/state/playback'
import type { SimMarker } from '@/types/forge'
import { Icon } from './ui'

const SPEEDS = [0.05, 0.1, 0.25, 0.5, 1, 2, 4]

/** `jumpTo` gives the time to open for a marker, when that isn't the marker's own time. */
export function Transport({ playback, markers = [], jumpTo = markerTime }: { playback: Playback; markers?: SimMarker[]; jumpTo?: (m: SimMarker) => number }) {
  const s = playback.use()
  const slider = useRef<HTMLInputElement>(null)
  const time = useRef<HTMLSpanElement>(null)
  useEffect(() => playback.onReadout((t) => {
    if (slider.current) {
      slider.current.max = String(playback.duration || 1)
      slider.current.value = String(t)
      slider.current.setAttribute('aria-valuetext', si(t, 's'))
    }
    if (time.current) time.current.textContent = `${si(t, 's')} of ${si(playback.duration, 's')}`
  }), [playback])
  useEffect(() => {
    const key = (e: KeyboardEvent) => {
      if (e.code !== 'Space' || (e.target as HTMLElement).closest('input:not([type=range]),textarea,select,button,summary,[role=button],[contenteditable=true]')) return
      e.preventDefault()
      playback.toggle()
    }
    window.addEventListener('keydown', key)
    return () => window.removeEventListener('keydown', key)
  }, [playback])
  // Samples can still be arriving, so marker positions use the length known now.
  const d = playback.duration || 1
  return (
    <div className="flex items-center gap-2 border-t border-edge bg-panel px-3 py-2" data-testid="transport" data-run={s.runId}>
      <button className="btn px-2" aria-label="Back one frame" onClick={() => playback.stepFrames(-1)}><Icon name="back" /></button>
      <button className="btn btn-main px-3" aria-label={s.playing && !s.ended ? 'Pause' : 'Play'} title={s.ended ? 'Watch again (Space)' : undefined} onClick={() => playback.toggle()}><Icon name={s.playing && !s.ended ? 'pause' : 'play'} /></button>
      <button className="btn px-2" aria-label="Forward one frame" onClick={() => playback.stepFrames(1)}><Icon name="next" /></button>
      <div className="relative mx-2 min-w-24 flex-1">
        <input ref={slider} type="range" aria-label="Time" min={0} step="any" defaultValue={0} className="block w-full accent-beam"
          onChange={(e) => { playback.pause(); playback.seek(Number(e.target.value)) }} />
        {markers.map((m) => {
          const t = markerTime(m)
          return (
            <button key={`${m.kind}${t}`} data-testid="marker" title={`${m.message}, ${si(t, 's')}`} onClick={() => { playback.pause(); playback.seek(jumpTo(m)) }}
              className="absolute -top-3.5 -translate-x-1/2 text-bad" style={{ left: `calc(8px + (100% - 16px) * ${Math.min(1, t / d)})` }}>
              <Icon name="warn" size={14} /><span className="sr-only">{m.message}</span>
            </button>
          )
        })}
      </div>
      <span ref={time} data-testid="time" className="h-4 w-40 shrink-0 text-right font-read text-xs leading-4 [contain:strict]" />
      <label className="flex items-center gap-1.5 text-sm text-soft">Speed
        <select className="field w-auto py-1" value={s.speed} onChange={(e) => playback.setSpeed(Number(e.target.value))}>
          {SPEEDS.map((v) => <option key={v} value={v}>{v}×</option>)}
        </select>
      </label>
      <span className="hidden w-36 shrink-0 text-sm text-soft @3xl:inline" title="Simulated time shown per second of watching">
        {playback.rate ? `1 s here is ${si(playback.rate, 's', 2)}` : ''}
      </span>
      <button className={`btn px-2 ${s.loop ? 'btn-on' : ''}`} aria-pressed={s.loop} aria-label="Repeat" onClick={() => playback.setLoop(!s.loop)}><Icon name="loop" /></button>
      <button className="btn px-2" aria-label="Save the numbers as a table" title="Save the numbers as a table (CSV) for a spreadsheet" disabled={!playback.run}
        onClick={() => { if (playback.run) saveFile('recording.csv', new Blob([toCsv(playback.run)], { type: 'text/csv' })) }}><Icon name="download" /></button>
    </div>
  )
}
