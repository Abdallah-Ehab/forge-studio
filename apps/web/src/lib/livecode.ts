import type { Bench, BenchRun, Change, ControlValue } from './bench'
import { addChange, firstOf, withPending } from './bench'
import type { Display, Picture } from './displays'
import { RunFrames } from './frames'
import type { SimCheck } from '@/types/forge'

interface Started { session_id: string; channels: string[]; dt: number; displays: Display[]; unfinished: string[] }
interface Step {
  first: number; samples: string; serial: string; speed: number; problems: string[]; checks: SimCheck[]; ended: string | null
  pictures: ({ ref: string } & Picture)[]
  parts: { ref: string; name: string; answered: boolean; message: string }[]
}
type Call = (tool: string, args: object) => Promise<unknown>

/** What the panel beside the circuit shows. */
export interface CodeState { ref: string; serial: string; displays: Display[]; parts: Step['parts']; speed: number }
const SERIAL = 6000 // characters that stay
const PICTURES = 400
const TELL_MS = 250
let count = 0

/**
 * Code and circuit that keep running on the server. This asks for what is new again and again, and passes on what the
 * user does. It has the same face as `LiveRun`, which does it for circuits without code.
 */
export class LiveCode {
  readonly rate = 1
  readonly pwm = false
  frames: RunFrames | null = null
  state: CodeState
  private session: string | null = null
  private stopped = false
  private changes: Change[] = []
  private text = ''
  private bench: Bench
  private told = 0

  constructor(private readonly o: {
    ref: string; bench: Bench; call: Call
    onSamples: (frames: RunFrames, speed: number) => void
    /** A few times a second, for everything that isn't drawn from the samples. */
    onResult: (result: BenchRun, frames: RunFrames, state: CodeState) => void
    onEnd: (why: unknown) => void
  }) {
    this.bench = o.bench
    this.state = { ref: o.ref, serial: '', displays: [], parts: [], speed: 1 }
    void this.go()
  }

  get waiting(): Map<string, ControlValue> { return new Map(this.changes.map((c) => [c.control, c.value])) }
  /** Nothing has to be done to start again with other settings, so this is never asked for. */
  get settled(): boolean { return false }
  change(control: string, value: ControlValue, each = false): void { this.changes = addChange(this.changes, control, value, each) }
  send(text: string): void { this.text += text }
  stop(): null {
    if (!this.stopped) {
      this.stopped = true
      if (this.session) void this.o.call('firmware_live_stop', { session_id: this.session, changes: this.changes }).catch(() => undefined)
    }
    return null
  }

  private async go(): Promise<void> {
    try {
      const made = (await this.o.call('firmware_live_start', { ref: this.o.ref })) as Started
      this.session = made.session_id
      if (this.stopped) { this.stopped = false; this.stop(); return } // stopped while it compiled
      this.frames = new RunFrames(`live-code-${++count}`, 'spice_tran', made.channels, 0, made.dt)
      this.state = { ...this.state, displays: made.displays }
      while (!this.stopped) await this.step(made)
    } catch (e) { if (!this.stopped) { this.stop(); this.o.onEnd(e) } }
  }

  private async step(made: Started): Promise<void> {
    const { now: changes, later } = firstOf(this.changes)
    const text = this.text.slice(0, 1000)
    this.changes = later
    this.text = this.text.slice(text.length)
    this.bench = withPending(this.bench, new Map(changes.map((c) => [c.control, c.value])))
    const out = (await this.o.call('firmware_live_step', { session_id: made.session_id, changes, text: text || null })) as Step
    if (this.stopped) return
    const frames = this.frames!
    if (out.samples) {
      frames.append({ run_id: frames.runId, kind: 'spice_tran', t0: out.first * made.dt, dt: made.dt, channels: made.channels, frames: out.samples })
      this.o.onSamples(frames, out.speed)
    }
    this.state = {
      ...this.state, speed: out.speed, parts: out.parts, serial: (this.state.serial + out.serial).slice(-SERIAL),
      displays: out.pictures.length ? this.state.displays.map((d) => ({ ...d, pictures: [...d.pictures, ...out.pictures.filter((p) => p.ref === d.ref)].slice(-PICTURES) })) : this.state.displays,
    }
    const now = performance.now()
    if (frames.count && (now - this.told > TELL_MS || changes.length || out.ended)) {
      this.told = now
      this.o.onResult({
        bench: this.bench, error: null, problems: out.problems, unfinished: made.unfinished, checks: out.checks, levels: levelsOf(frames), assumptions: [
          'The code runs in an emulator of the ATmega328P chip (avr8js). Between the two, about 0.02 s can pass until the code notices a button',
          'Live mode calculates a little less exactly than a recorded run. Use Run code in the Code tab for exact values',
        ], changed_at: null, frames: [],
      }, frames, this.state)
    }
    if (out.ended) { this.stopped = true; this.o.onEnd(out.ended) }
  }
}

/** The last value of every channel, and the largest of the last second. */
function levelsOf(f: RunFrames): BenchRun['levels'] {
  const from = Math.max(0, f.count - Math.round(1 / f.dt))
  return f.channels.map((channel, c) => {
    const unit = channel.startsWith('V') ? 'V' : 'A'
    let peak = 0
    for (let i = from; i < f.count; i++) peak = Math.max(peak, Math.abs(f.data[i * f.width + c]!))
    return { channel, final: { value: f.data[(f.count - 1) * f.width + c]!, unit }, peak: { value: peak, unit } }
  })
}
