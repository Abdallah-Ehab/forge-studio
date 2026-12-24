import { useEffect, useRef, useState } from 'react'
import { errorText } from '@/lib/api'
import { pictureAt, pixels, type Display } from '@/lib/displays'
import type { Playback } from '@/state/playback'
import { api, useStudio } from '@/state/studio'

/** The displays of a code run, showing what they showed at the time of the playback. */
export function Displays({ runId, playback, className = '' }: { runId: string; playback: Playback; className?: string }) {
  const projectId = useStudio((s) => s.projectId)
  const [got, setGot] = useState<{ displays?: Display[]; error?: string }>({})
  useEffect(() => {
    let gone = false
    setGot({})
    void api.callTool(projectId!, 'firmware_get_display', { run_id: runId, frames: true }).then(
      (out) => { if (!gone) setGot(out as { displays: Display[] }) },
      (e) => { if (!gone) setGot({ error: errorText(e, 'The displays can’t be shown.') }) })
    return () => { gone = true }
  }, [projectId, runId])
  if (got.error) return <p role="alert" className="text-bad">{got.error}</p>
  return <div className={`flex flex-wrap items-start gap-3 ${className}`}>{got.displays?.map((d) => <Screen key={d.ref} d={d} playback={playback} />)}</div>
}

const LIT: Record<string, string> = { white: '#e9f6ff', red: '#ff4b3e' }
const LAMP = 14 // px of one LED of a matrix

export function Screen({ d, playback }: { d: Display; playback: Playback }) {
  const canvas = useRef<HTMLCanvasElement>(null)
  const lamps = d.width <= 32
  const size = lamps ? LAMP * 2 : 6 // of one pixel, twice as fine as it is shown
  useEffect(() => {
    const c = canvas.current!
    const g = c.getContext('2d')!
    const colour = LIT[d.colour] ?? LIT.white!
    let shown: number | null | undefined
    return playback.onTick((t) => {
      const now = pictureAt(d, t)
      if (now === shown) return
      shown = now
      const light = now === null ? 0 : d.pictures[now]!.light
      const lit = pixels(d, now)
      g.fillStyle = '#04080b'
      g.fillRect(0, 0, c.width, c.height)
      const spot = (i: number) => {
        const [x, y] = [(i % d.width) * size, Math.floor(i / d.width) * size]
        if (lamps) { g.beginPath(); g.arc(x + size / 2, y + size / 2, size * 0.4, 0, 7); g.fill() } else g.fillRect(x, y, size - 1, size - 1)
      }
      if (lamps) { g.fillStyle = '#2a1414'; lit.forEach((on, i) => { if (!on) spot(i) }) }
      // Even the lowest brightness can be read well on a real display.
      g.globalAlpha = 0.45 + 0.55 * light
      g.fillStyle = colour
      lit.forEach((on, i) => { if (on) spot(i) })
      g.globalAlpha = 1
      c.dataset.lit = String(light ? lit.filter(Boolean).length : 0)
    })
  }, [d, playback, lamps, size])
  return (
    <figure className="max-w-full">
      <canvas ref={canvas} role="img" aria-label={`${d.ref}, the ${d.name}`} width={d.width * size} height={d.height * size}
        className="block h-auto max-w-full rounded border border-edge2" style={{ width: (d.width * size) / 2 }} />
      <figcaption className="mt-1 text-soft"><span className="font-semibold text-ink">{d.ref}</span> {d.name}{!d.pictures.length && ', dark all the time'}</figcaption>
    </figure>
  )
}
