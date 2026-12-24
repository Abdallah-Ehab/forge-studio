import { useEffect, useRef, useState } from 'react'
import { errorText } from '@/lib/api'
import { bytesOf, coloursOf, noteOf, pictureAt, pixels, type Display } from '@/lib/displays'
import type { Playback } from '@/state/playback'
import { api, useStudio } from '@/state/studio'
import { Icon } from './ui'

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

const LIT: Record<string, string> = { white: '#e9f6ff', red: '#ff4b3e', lcd: '#f2f9ff' }
const LAMP = 14 // px of one LED of a matrix

type Paint = (g: CanvasRenderingContext2D, d: Display, picture: number | null) => number

/** Pixels that are on or off: a graphic display, a matrix of lamps or letters. Returns how many are on. */
const paintDots: Paint = (g, d, now) => {
  const lamps = d.width <= 32
  const size = dotSize(d)
  const light = now === null ? 0 : d.pictures[now]!.light
  const lit = pixels(d, now)
  const lcd = d.colour === 'lcd'
  g.fillStyle = lcd ? '#0a1330' : '#04080b'
  g.fillRect(0, 0, g.canvas.width, g.canvas.height)
  if (lcd && light) { g.globalAlpha = light; g.fillStyle = '#1c46c8'; g.fillRect(0, 0, g.canvas.width, g.canvas.height); g.globalAlpha = 1 }
  const [left, top] = lcd ? [size * 2, size * 2] : [0, 0]
  const spot = (i: number) => {
    const [x, y] = [left + (i % d.width) * size, top + Math.floor(i / d.width) * size]
    if (lamps) { g.beginPath(); g.arc(x + size / 2, y + size / 2, size * 0.4, 0, 7); g.fill() } else g.fillRect(x, y, size - 1, size - 1)
  }
  if (lamps) { g.fillStyle = '#2a1414'; lit.forEach((on, i) => { if (!on) spot(i) }) }
  if (lcd) { // the places of the letters can be seen, also without any
    g.fillStyle = 'rgba(255,255,255,.05)'
    for (let line = 0; line < 2; line++) for (let i = 0; i < 16; i++) g.fillRect(left + i * 6 * size, top + line * 9 * size, 5 * size, 8 * size)
  }
  // Even the lowest brightness can be read well on a real display.
  g.globalAlpha = 0.45 + 0.55 * light
  g.fillStyle = LIT[d.colour] ?? LIT.white!
  lit.forEach((on, i) => { if (on) spot(i) })
  g.globalAlpha = 1
  return light ? lit.filter(Boolean).length : 0
}
const dotSize = (d: Display) => (d.width <= 32 ? LAMP * 2 : 6) // of one pixel, twice as fine as it is shown

const LED = 44 // canvas px for each LED of a strip
const ROW = 16
/** Lights that each have a colour, in lines of 16 or in a ring, or a single one. */
const paintColours: Paint = (g, d, now) => {
  const { width, height } = g.canvas
  g.fillStyle = '#04080b'
  g.fillRect(0, 0, width, height)
  const colours = coloursOf(d, now)
  const spread = d.look === 'lamp' ? 1.35 : 0.85
  colours.forEach((c, i) => {
    const turn = (i / d.width) * 2 * Math.PI - Math.PI / 2
    const [x, y] = d.look === 'ring' ? [width / 2 + Math.cos(turn) * (width / 2 - LED * 0.7), height / 2 + Math.sin(turn) * (height / 2 - LED * 0.7)]
      : [((i % ROW) + 0.5) * (d.look === 'lamp' ? width : LED), (Math.floor(i / ROW) + 0.5) * (d.look === 'lamp' ? height : LED)]
    g.fillStyle = '#1b242b'
    g.beginPath(); g.arc(x, y, LED * 0.32, 0, 7); g.fill()
    const strong = Math.max(...c)
    if (!strong) return
    // Red, green and blue together are white in the middle, and the glow around it shows the colour.
    const glow = g.createRadialGradient(x, y, 0, x, y, LED * spread)
    glow.addColorStop(0, `rgba(${c.map((v) => Math.round(v + (255 - v) * 0.45 * (strong / 255))).join()},1)`)
    glow.addColorStop(0.35, `rgba(${c.join()},.95)`)
    glow.addColorStop(1, `rgba(${c.join()},0)`)
    g.globalCompositeOperation = 'lighter'
    g.fillStyle = glow
    g.fillRect(x - LED * spread, y - LED * spread, 2 * LED * spread, 2 * LED * spread)
    g.globalCompositeOperation = 'source-over'
  })
  return colours.filter((c) => c.some(Boolean)).length
}

const [DIGIT_W, DIGIT_H] = [72, 116]
/** Segments A to G as lines from point to point, on a field of 1 x 2. */
const SEGMENTS: [number, number, number, number][] = [[0, 0, 1, 0], [1, 0, 1, 1], [1, 1, 1, 2], [0, 2, 1, 2], [0, 1, 0, 2], [0, 0, 0, 1], [0, 1, 1, 1]]
const paintDigits: Paint = (g, d, now) => {
  g.fillStyle = '#04080b'
  g.fillRect(0, 0, g.canvas.width, g.canvas.height)
  const light = now === null ? 0 : d.pictures[now]!.light
  const digits = bytesOf(d, now, d.width).map((b) => (light ? b : 0))
  g.lineCap = 'round'
  g.lineWidth = 9
  const on = (yes: boolean) => { g.globalAlpha = yes ? 0.5 + 0.5 * light : 1; g.strokeStyle = g.fillStyle = yes ? LIT.red! : '#231010' }
  digits.forEach((b, n) => {
    const left = n * DIGIT_W + 14
    const at = (x: number, y: number): [number, number] => [left + x * 38 + (2 - y) * 4, 16 + y * 41]
    SEGMENTS.forEach(([x0, y0, x1, y1], k) => {
      on(!!((b >> k) & 1))
      const [[ax, ay], [bx, by]] = [at(x0, y0), at(x1, y1)]
      const short = 7 / Math.hypot(bx - ax, by - ay)
      g.beginPath(); g.moveTo(ax + (bx - ax) * short, ay + (by - ay) * short); g.lineTo(bx - (bx - ax) * short, by - (by - ay) * short); g.stroke()
    })
    const colon = d.width === 4
    if (colon && n !== 1) return
    on(!!(b & 128))
    for (const y of colon ? [0.6, 1.4] : [2]) { const [x, h] = at(colon ? 1.36 : 1.3, y); g.beginPath(); g.arc(x, h, 5, 0, 7); g.fill() }
  })
  g.globalAlpha = 1
  return digits.reduce((sum, b) => sum + b.toString(2).replaceAll('0', '').length, 0)
}

function sizeOf(d: Display): [number, number] {
  if (d.look === 'digits') return [d.width * DIGIT_W + 4, DIGIT_H]
  if (d.look === 'lamp') return [LED * 2.4, LED * 2.4]
  if (d.look === 'ring') { const s = Math.max(4 * LED, (d.width * LED) / Math.PI + LED * 1.4); return [s, s] }
  if (d.look === 'pixels') return [Math.min(ROW, d.width) * LED, Math.ceil(d.width / ROW) * LED]
  const [size, edge] = [dotSize(d), d.colour === 'lcd' ? 4 : 0]
  return [(d.width + edge) * size, (d.height + edge) * size]
}

export function Screen({ d, playback }: { d: Display; playback: Playback }) {
  return d.look === 'sound' ? <Sound d={d} playback={playback} /> : <Panel d={d} playback={playback} />
}

function Panel({ d, playback }: { d: Display; playback: Playback }) {
  const canvas = useRef<HTMLCanvasElement>(null)
  const [width, height] = sizeOf(d)
  useEffect(() => {
    const c = canvas.current!
    const g = c.getContext('2d')!
    const paint = d.look === 'digits' ? paintDigits : d.look && d.look !== 'dots' ? paintColours : paintDots
    let shown: number | null | undefined
    return playback.onTick((t) => {
      const now = pictureAt(d, t)
      if (now === shown) return
      shown = now
      c.dataset.lit = String(paint(g, d, now))
      c.dataset.text = now === null ? '' : (d.pictures[now]!.text ?? '')
    })
  }, [d, playback])
  return (
    <figure className="max-w-full">
      <canvas ref={canvas} role="img" aria-label={`${d.ref}, the ${d.name}`} width={width} height={height}
        className="block h-auto max-w-full rounded border border-edge2" style={{ width: width / 2 }} />
      <figcaption className="mt-1 text-soft"><span className="font-semibold text-ink">{d.ref}</span> {d.name}{!d.pictures.length && ', dark all the time'}</figcaption>
    </figure>
  )
}

/** The tone of a buzzer in numbers, and to hear if the user wants that. It is silent at first. */
function Sound({ d, playback }: { d: Display; playback: Playback }) {
  const readout = useRef<HTMLSpanElement>(null)
  const [loud, setLoud] = useState(false)
  useEffect(() => {
    const audio = loud ? new AudioContext() : null
    const tone = audio?.createOscillator()
    const volume = audio?.createGain()
    if (audio && tone && volume) {
      tone.type = 'square'
      volume.gain.value = 0
      tone.connect(volume).connect(audio.destination)
      tone.start()
    }
    let quiet: ReturnType<typeof setTimeout> | undefined
    let before = NaN
    const off = playback.onTick((t) => {
      const now = pictureAt(d, t)
      const hertz = now === null ? 0 : (d.pictures[now]!.hertz ?? 0)
      if (readout.current) {
        readout.current.textContent = hertz ? `${Math.round(hertz)} Hz, ${noteOf(hertz)}` : 'silent'
        readout.current.dataset.hertz = String(Math.round(hertz))
        readout.current.classList.toggle('text-beam', hertz > 0)
      }
      if (!audio || !tone || !volume) return
      const moving = t !== before
      before = t
      if (hertz) tone.frequency.setValueAtTime(hertz, audio.currentTime)
      volume.gain.setTargetAtTime(hertz && moving ? 0.04 : 0, audio.currentTime, 0.004)
      clearTimeout(quiet)
      quiet = setTimeout(() => volume.gain.setTargetAtTime(0, audio.currentTime, 0.01), 120) // nothing moves any more
    })
    return () => { off(); clearTimeout(quiet); void audio?.close() }
  }, [d, playback, loud])
  return (
    <figure className="max-w-full" role="group" aria-label={`${d.ref}, the ${d.name}`}>
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1.5 rounded border border-edge2 bg-screen px-3 py-2">
        <Icon name={loud ? 'loud' : 'mute'} className="shrink-0 text-soft" />
        <span ref={readout} data-testid={`tone-${d.ref}`} className="min-w-26 flex-1 font-read text-sm whitespace-nowrap">silent</span>
        <button type="button" className={`btn whitespace-nowrap ${loud ? 'btn-on' : ''}`} aria-pressed={loud} onClick={() => setLoud(!loud)}>{loud ? 'Sound off' : 'Sound on'}</button>
      </div>
      <figcaption className="mt-1 text-soft"><span className="font-semibold text-ink">{d.ref}</span> {d.name}{!d.pictures.length && ', silent all the time'}</figcaption>
    </figure>
  )
}
