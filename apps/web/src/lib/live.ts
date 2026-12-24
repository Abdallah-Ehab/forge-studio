import type { BenchRun, ControlValue } from './bench'
import { RunFrames } from './frames'

export interface Change { control: string; value: ControlValue }
export interface Moment { at: number; changes: Change[] }
/** What somebody did with the controls. Times are in seconds. `powerOn` is when the supplies come on, if they start off. */
export interface Performance { before: Change[]; moments: Moment[]; length: number; powerOn?: number }

const seconds = (value: number) => ({ value, unit: 's' })
/** As the server's tools want it. */
export const toArgs = (p: Performance) => ({
  before: p.before, length: seconds(p.length), moments: p.moments.map((m) => ({ at: seconds(m.at), changes: m.changes })),
  ...(p.powerOn === undefined ? {} : { power_on: seconds(p.powerOn) }),
})

export function toFrames(result: BenchRun, id: string): RunFrames | null {
  const first = result.frames[0]
  if (!first) return null
  const frames = new RunFrames(id, first.kind, first.channels, first.t0, first.dt)
  for (const batch of result.frames) frames.append(batch)
  return frames
}

const FRAMES_PER_S = 200 // of watching
const AHEAD_S = 1.5 // of watching: how far each simulation looks ahead
const MIN_GAP = 1e-4
let count = 0

interface Step { at: number; wall: number; sent: boolean; changes: Change[] }
/** One simulation that keeps being repeated and made longer. Its circuit was settled at `t0`. */
interface Session { t0: number; before: Map<string, ControlValue>; steps: Step[] }

export interface LiveOptions {
  /** Controls and their values now. */
  controls: Map<string, ControlValue>
  /** PWM is far too fast to follow, so time goes 50 times slower. */
  pwm: boolean
  play: (args: ReturnType<typeof toArgs> & { start: { value: number; unit: string } }) => Promise<BenchRun>
  /** How far the user has watched, in seconds of simulated time. */
  clock: () => number
  /** New samples. `chunk` holds only those. */
  onResult: (result: BenchRun, chunk: RunFrames, frames: RunFrames) => void
  /** It ended by itself: at its limit, or because the circuit can't be simulated. */
  onEnd: (failed: BenchRun | unknown | null) => void
}

/**
 * Time that keeps going. The simulator can only calculate whole runs, so this always has the near future ready. When the user
 * operates something, that future is dropped and time waits a moment for the new one. Once nothing changes any more, a fresh
 * simulation from the settled circuit takes over, so the runs stay short.
 */
export class LiveRun {
  readonly rate: number
  readonly limit: number
  readonly pwm: boolean
  frames: RunFrames | null = null
  private readonly dt: number
  private readonly ahead: number
  private readonly now: Map<string, ControlValue>
  private readonly start: Map<string, ControlValue>
  private readonly all: Moment[] = []
  private session: Session
  /** The moment at which time waits for samples, and since when. */
  private held: { at: number; wall: number } | null
  private tryFresh = true
  private busy = false
  private stopped = false
  private peaks = { V: 0, I: 0 }
  private timer: ReturnType<typeof setInterval>

  constructor(private readonly o: LiveOptions) {
    this.pwm = o.pwm
    this.rate = o.pwm ? 0.02 : 1
    this.limit = o.pwm ? 0.8 : 60
    this.dt = this.rate / FRAMES_PER_S
    this.ahead = AHEAD_S * this.rate
    this.start = new Map(o.controls)
    this.now = new Map(o.controls)
    this.session = { t0: 0, before: new Map(o.controls), steps: [] }
    this.held = { at: 0, wall: performance.now() }
    this.timer = setInterval(() => void this.pump(), 50)
    void this.pump()
  }

  /** Nothing has changed for a while. */
  get settled(): boolean { return !this.held && !this.session.steps.length }

  /** Values that wait to be simulated. */
  get waiting(): Map<string, ControlValue> {
    return new Map(this.session.steps.filter((s) => !s.sent).flatMap((s) => s.changes.map((c) => [c.control, c.value] as const)))
  }

  change(control: string, value: ControlValue, each = false): void {
    if (this.stopped) return
    this.now.set(control, value)
    this.tryFresh = true
    const { steps, t0 } = this.session
    const last = steps.at(-1)
    if (!each && last && !last.sent && typeof value === 'number' && last.changes[0]!.control === control) {
      last.changes[0]!.value = value // a slider that is still moving
      void this.pump()
      return
    }
    const wall = performance.now()
    // While time waits, the user's own clock goes on, so a short press stays a short press.
    const t = this.held ? this.held.at + ((wall - this.held.wall) / 1000) * this.rate : this.o.clock()
    const at = Math.max(t, (last?.at ?? t0) + Math.max(MIN_GAP, this.dt))
    const step = { at, wall, sent: false, changes: [{ control, value }] }
    steps.push(step)
    this.all.push(step)
    if (!this.held) {
      this.held = { at, wall }
      this.frames?.truncate(at)
    }
    void this.pump()
  }

  /** Ends it, and returns what happened until now. */
  stop(): Performance {
    this.stopped = true
    clearInterval(this.timer)
    this.frames?.truncate(this.o.clock())
    const length = Math.max(this.frames?.duration ?? 0, MIN_GAP * 2)
    const moments = this.all.filter((m) => m.at < length - MIN_GAP / 2).map(({ at, changes }) => ({ at, changes }))
    const used = new Set(moments.flatMap((m) => m.changes.map((c) => c.control)))
    return { before: [...this.start].filter(([k]) => used.has(k)).map(([control, value]) => ({ control, value })), moments, length }
  }

  private async pump(): Promise<void> {
    if (this.busy || this.stopped) return
    const end = this.frames?.duration ?? 0
    if (!this.held) {
      if (this.o.clock() >= this.limit - this.dt * 2) { this.o.onEnd(null); return }
      if (end - this.o.clock() > this.ahead * 0.7 || end >= this.limit - this.dt * 2) return
    }
    this.busy = true
    try { await this.extend(this.held?.at ?? end) } catch (e) { if (!this.stopped) this.o.onEnd(e) } finally { this.busy = false }
    void this.pump()
  }

  private async extend(from: number): Promise<void> {
    const fresh = !this.held && this.tryFresh && this.steady()
    const session: Session = fresh ? { t0: from, before: new Map(this.now), steps: [] } : this.session
    for (const s of session.steps) s.sent = true
    const last = session.steps.at(-1)?.at ?? from
    const to = Math.max(Math.min(Math.max(from, last) + this.ahead, this.limit), last + MIN_GAP * 2, from + MIN_GAP * 2)
    const used = new Set(session.steps.flatMap((s) => s.changes.map((c) => c.control)))
    const result = await this.o.play({
      ...toArgs({
        before: [...session.before].filter(([k]) => used.has(k)).map(([control, value]) => ({ control, value })),
        moments: session.steps.map((s) => ({ at: s.at - session.t0, changes: s.changes.map((c) => ({ ...c })) })),
        length: to - session.t0,
      }), start: seconds(from - session.t0),
    })
    if (this.stopped) return
    const chunk = toFrames(result, 'chunk')
    if (!chunk) { this.o.onEnd(result); return }
    if (fresh && !this.joins(chunk)) { this.tryFresh = false; return }
    // Operated while this was calculated: only what came before that is still true.
    const next = this.session.steps.find((s) => !s.sent)
    // The circuit was already settled before, and the user is still watching that part, so they can operate it there too.
    if (fresh) this.session = { t0: from - this.ahead * 0.7, before: session.before, steps: this.session.steps.filter((s) => !s.sent) }
    if (!this.frames) this.frames = new RunFrames(`live-${++count}`, chunk.kind, chunk.channels, 0, this.dt)
    this.frames.extend(chunk, from, next ? Math.min(next.at, to) : to)
    chunk.channels.forEach((c) => {
      const kind = c[0] as 'V' | 'I'
      this.peaks[kind] = chunk.column(c).reduce((m, v) => Math.max(m, Math.abs(v)), this.peaks[kind])
    })
    this.held = next ? { at: next.at, wall: next.wall } : null
    this.o.onResult(result, chunk, this.frames)
  }

  /** The mean of every channel over some samples. */
  private means(f: RunFrames, from: number, to: number): number[] {
    const sums = f.channels.map(() => 0)
    const a = Math.max(0, Math.floor(from))
    const b = Math.max(a + 1, Math.min(f.count, Math.floor(to)))
    for (let i = a; i < b; i++) for (let c = 0; c < sums.length; c++) sums[c]! += f.data[i * f.width + c]!
    return sums.map((s) => s / (b - a))
  }
  private alike(a: number[], b: number[], share: number, channels: string[]): boolean {
    return a.every((v, i) => Math.abs(v - b[i]!) <= Math.max(1e-9, share * this.peaks[channels[i]![0] as 'V' | 'I']))
  }
  private steady(): boolean {
    const f = this.frames
    const n = Math.round((this.ahead / this.dt) * 0.4)
    if (!f || f.count < 2 * n || (this.session.steps.at(-1)?.at ?? 0) > (f.count - 2 * n) * f.dt) return false
    return this.alike(this.means(f, f.count - 2 * n, f.count - n), this.means(f, f.count - n, f.count), 0.005, f.channels)
  }
  /** A slowly charging capacitor can look steady. Then a settled circuit has other values, and this says no. */
  private joins(chunk: RunFrames): boolean {
    const f = this.frames!
    return this.alike(this.means(f, f.count - (this.ahead / this.dt) * 0.2, f.count), this.means(chunk, 0, (chunk.count / chunk.duration) * this.ahead * 0.2), 0.02, f.channels)
  }
}
