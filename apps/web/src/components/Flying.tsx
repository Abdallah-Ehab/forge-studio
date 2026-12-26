import { Grid } from '@react-three/drei'
import { useThree } from '@react-three/fiber'
import { useEffect, useRef, useState, type PointerEvent, type ReactNode } from 'react'
import type { Group, Mesh } from 'three'
import { Icon } from '@/components/ui'
import type { Control, ControlValue } from '@/lib/bench'
import { flownTo, stands, valueAt, WINDS, type FlightOut, type Sticks } from '@/lib/flight'
import { speedAt } from '@/lib/floor'
import type { RunFrames } from '@/lib/frames'
import { toBase } from '@/lib/units'
import type { Playback } from '@/state/playback'

const MARKS = { yes: ['Yes', 'text-good'], barely: ['Only just', 'text-warn'], no: ['No', 'text-bad'], unknown: ['Not known yet', 'text-soft'] } as const

/** Will it fly, how it flies now, and the wind. */
export function FlyingPanel({ out, frames, playback, operate }: { out: FlightOut; frames: RunFrames | null; playback: Playback; operate: ((id: string, value: ControlValue) => void) | null }) {
  const boxes = useRef<Record<string, HTMLSpanElement | null>>({})
  useEffect(() => {
    const show = (t: number) => {
      const p = frames && flownTo(frames, t)
      const text = {
        height: `${Math.round((p?.up ?? 0) * 100) + 0} cm`, speed: `${(p ? speedAt(frames, t) : 0).toFixed(1)} m/s`,
        leans: `${Math.round(((p?.leans ?? 0) * 180) / Math.PI)}°`, away: `${(p ? Math.hypot(p.x, p.y) : 0).toFixed(1)} m`,
      }
      for (const [k, v] of Object.entries(text)) { const box = boxes.current[k]; if (box) box.textContent = v }
    }
    show(0)
    return frames ? playback.onReadout(show) : undefined
  }, [frames, playback])
  const c = out.check
  const row = (key: string, label: string) => <p className="flex justify-between gap-2"><span className="text-soft">{label}</span><span ref={(e) => { boxes.current[key] = e }} data-testid={`fly-${key}`} className="font-read text-xs" /></p>
  return (
    <section aria-label="Flying" className="grid gap-1 border-b border-edge p-3">
      <h3 className="font-semibold">Will it fly?</h3>
      {c && <div data-testid="fly-check" data-verdict={c.verdict}>
        <p><b className={`font-semibold ${MARKS[c.verdict][1]}`}>{MARKS[c.verdict][0]}.</b> {c.says.replace(/^(Yes|No|Only just)\. /, '')}</p>
        {c.problems.filter((p) => !c.says.startsWith(p)).map((p) => <p key={p} className="mt-1 flex gap-1.5 text-warn"><Icon name="warn" className="mt-0.5 shrink-0" />{p}</p>)}
        {!!c.rotors.length && <details className="mt-1 text-soft"><summary>Each motor while it hovers</summary>
          <table className="mt-1 w-full text-xs"><thead><tr className="text-left"><th className="font-normal">Motor</th><th className="font-normal">Pushes</th><th className="font-normal">Can push</th><th className="font-normal">Throttle</th><th className="font-normal">Current</th></tr></thead>
            <tbody className="font-read text-ink">{c.rotors.map((r) => <tr key={r.joint_id}><td>{r.motor}</td><td>{r.share.value} g</td><td>{r.most.value} g</td><td>{Math.round(r.throttle * 100)} %</td><td>{r.current.value} A</td></tr>)}</tbody></table>
          <p className="mt-1">All parts weigh {c.mass.value} g. Wires and screws count only if they are in the 3D model.</p></details>}
      </div>}
      {out.works && <>
        <h3 className="mt-2 font-semibold">Flying</h3>
        {row('height', 'Height')}{row('speed', 'Speed')}{row('leans', 'Leans')}{row('away', 'Away from the start')}
        {operate && <Wind out={out} operate={operate} />}
      </>}
    </section>
  )
}

const MOST_WIND = 10
function Wind({ out, operate }: { out: FlightOut; operate: (id: string, value: ControlValue) => void }) {
  const [now, setNow] = useState([toBase(out.flight.wind_x), toBase(out.flight.wind_y)])
  return <>{['Wind to the front', 'Wind to the left'].map((label, n) => (
    <label key={label} className="flex items-center justify-between gap-2"><span className="text-soft">{label}</span>
      <span className="flex items-center gap-2"><input type="range" className="w-24 accent-beam" min={-MOST_WIND} max={MOST_WIND} step={0.5} value={now[n]} onChange={(e) => { const v = Number(e.target.value); setNow(now.map((x, k) => (k === n ? v : x))); operate(WINDS[n]!, v) }} />
        <span className="w-14 text-right font-read text-xs">{now[n]} m/s</span></span></label>
  ))}</>
}

/** A remote control with two sticks. The left one stays at its height, and everything else springs back. */
export function RemoteControl({ s, set, chips }: { s: Sticks; set: (id: string, value: ControlValue) => void; chips: (c: Control) => ReactNode }) {
  const on = s.switchA !== null && (s.switchA.value as number) > 50
  return (
    <div role="group" aria-label={`Remote control ${s.ref}`} className="grid gap-2">
      <p><b className="font-semibold">{s.ref}</b> <span className="text-soft">Remote control</span></p>
      {s.switchA && <div className="flex items-center gap-2"><button role="switch" aria-checked={on} className={`btn flex-1 ${on ? 'btn-on' : ''}`} onClick={() => set(s.switchA!.id, on ? 0 : 100)}>Switch A: {on ? 'on' : 'off'}</button>{chips(s.switchA)}</div>}
      <div className="grid grid-cols-2 gap-3">
        <Stick label="Left stick" across={s.yaw} along={s.throttle} stays set={set} words={['Turn', 'Throttle']} chips={chips} />
        <Stick label="Right stick" across={s.roll} along={s.pitch} set={set} words={['Roll', 'Pitch']} chips={chips} />
      </div>
      {s.knob && <label className="flex items-center justify-between gap-2"><span className="text-soft">Knob</span><input type="range" className="flex-1 accent-beam" min={s.knob.minimum!} max={s.knob.maximum!} value={s.knob.value as number} onChange={(e) => set(s.knob!.id, Number(e.target.value))} /></label>}
    </div>
  )
}

const EDGE = 0.12 // of the pad, so that the knob stays inside
function Stick({ label, across, along, stays = false, set, words, chips }: { label: string; across: Control; along: Control; stays?: boolean; set: (id: string, value: ControlValue) => void; words: [string, string]; chips: (c: Control) => ReactNode }) {
  const held = useRef(false)
  const [x, y] = stands(across, along)
  const move = (e: PointerEvent<HTMLDivElement>) => {
    const b = e.currentTarget.getBoundingClientRect()
    const at = (v: number) => (v - EDGE) / (1 - 2 * EDGE)
    set(across.id, valueAt(across, at((e.clientX - b.left) / b.width)))
    set(along.id, valueAt(along, 1 - at((e.clientY - b.top) / b.height)))
  }
  const drop = () => {
    if (!held.current) return
    held.current = false
    set(across.id, valueAt(across, 0.5))
    if (!stays) set(along.id, valueAt(along, 0.5))
  }
  const last = useRef(drop)
  last.current = drop
  useEffect(() => () => last.current(), [])
  const place = (v: number) => `${(EDGE + v * (1 - 2 * EDGE)) * 100}%`
  return (
    <div>
      <div role="group" aria-label={`${label}: ${words[0]} ${across.value} %, ${words[1]} ${along.value} %`} data-testid={label === 'Left stick' ? 'stick-left' : 'stick-right'}
        className="relative aspect-square cursor-grab touch-none rounded-lg border border-edge2 bg-screen select-none active:cursor-grabbing"
        onPointerDown={(e) => { e.currentTarget.setPointerCapture(e.pointerId); held.current = true; move(e) }} onPointerMove={(e) => { if (held.current) move(e) }}
        onPointerUp={drop} onPointerCancel={drop} onLostPointerCapture={drop}>
        <span className="absolute inset-y-3 left-1/2 w-px bg-edge2" /><span className="absolute inset-x-3 top-1/2 h-px bg-edge2" />
        <span className="absolute size-7 -translate-x-1/2 -translate-y-1/2 rounded-full border-2 border-beam bg-panel" style={{ left: place(x), top: place(1 - y) }} />
      </div>
      {([[words[0], across], [words[1], along]] as const).map(([word, c]) => <p key={word} className="mt-1 flex items-baseline justify-between gap-1 text-xs"><span className="whitespace-nowrap text-soft">{word} <span className="font-read text-ink">{String(c.value)}</span></span>{chips(c)}</p>)}
    </div>
  )
}

/** A wide floor under a machine that flies, and a mark below it that shows how high it is. */
export function FlightScene({ frames, playback, level }: { frames: RunFrames | null; playback: Playback; level: number }) {
  const invalidate = useThree((s) => s.invalidate)
  const spot = useRef<Group>(null)
  const pole = useRef<Mesh>(null)
  useEffect(() => {
    const put = (t: number) => {
      const p = frames && flownTo(frames, t)
      if (!spot.current || !pole.current) return
      spot.current.visible = !!p && p.up > 0.02
      if (p) { spot.current.position.set(p.x, level, -p.y); pole.current.scale.y = Math.max(p.up, 1e-3); pole.current.position.y = p.up / 2 }
      invalidate()
    }
    put(playback.t)
    return frames ? playback.onTick(put) : undefined
  }, [frames, playback, level, invalidate])
  return <>
    <Grid position={[0, level - 0.001, 0]} infiniteGrid cellSize={0.1} sectionSize={1} cellThickness={0.5} sectionThickness={1} cellColor="#1d4454" sectionColor="#4f9fb8" fadeDistance={16} fadeStrength={1.5} raycast={() => null} />
    <group ref={spot} visible={false}>
      <mesh rotation={[-Math.PI / 2, 0, 0]} position={[0, 0.002, 0]} raycast={() => null}><ringGeometry args={[0.05, 0.058, 40]} /><meshBasicMaterial color="#ffd23e" transparent opacity={0.8} /></mesh>
      <mesh ref={pole} raycast={() => null}><cylinderGeometry args={[0.0015, 0.0015, 1, 6]} /><meshBasicMaterial color="#ffd23e" transparent opacity={0.5} /></mesh>
    </group>
  </>
}
