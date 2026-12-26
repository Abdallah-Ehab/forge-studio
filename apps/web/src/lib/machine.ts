import { addChange, firstOf, type Change, type Control, type ControlValue } from './bench'
import type { Display } from './displays'
import { RunFrames } from './frames'
import type { CodeState } from './livecode'
import type { FlightOut } from './flight'
import type { FloorOut } from './floor'
import type { Thing } from './things'
import type { Quantity, QuantityVec3 } from '@/types/forge'

export type Link =
  | { kind: 'switch'; ref: string; joint_id: string; pressed: 'above' | 'below'; at: Quantity }
  | { kind: 'knob'; ref: string; joint_id: string; at_zero: Quantity; at_full: Quantity }
  | { kind: 'angle'; ref: string; joint_id: string; at_home: Quantity; turns: number }
  | { kind: 'distance'; ref: string; joint_id: string; at_zero: Quantity; grows: 'above' | 'below' }
  | { kind: 'sight'; ref: string; instance_id: string; point: QuantityVec3; direction: [number, number, number] }
  | { kind: 'line'; ref: string; instance_id: string; point: QuantityVec3 }
  | { kind: 'motion'; ref: string; instance_id: string; point: QuantityVec3; x_axis: [number, number, number]; z_axis: [number, number, number] }
  | { kind: 'servo'; ref: string; centre: Quantity; at_centre: Quantity; per_degree: Quantity }
/** What became of a floor that was sent. `conflict`: somebody else has changed it since it was read. */
export type FloorSaved = 'saved' | 'conflict' | { error: string }
export interface MachineJoint { joint_id: string; turns: boolean; start: Quantity; lower: Quantity | null; upper: Quantity | null; by_hand: string | null }
export interface MachineMotor { actuator_id: string; ref: string | null; joint_id: string; works: boolean; message: string }
/** How circuit and moving parts belong together, from `machine_get`. */
export interface Machine {
  motors: MachineMotor[]; joints: MachineJoint[]; links: Link[]; says: string[]
  linkable: { ref: string; kind: Link['kind']; name: string; component_id: string }[]
  lights: { ref: string; name: string; color: string; bright: number }[]
  /** What a machine on wheels drives over. */
  floor: FloorOut | null
  /** For a machine with propellers. */
  flight: FlightOut | null
  /** Which floor that is, to notice when somebody else has changed it. */
  floor_revision: string
  /** Loose things on the table, and how high the table is. */
  things: Thing[]; table: Quantity; things_revision: string
  code: string | null; controls: Control[]; problems: string[]; assumptions: string[]
}
interface Started { session_id: string; channels: string[]; motion: string[]; dt: number; displays: Display[]; unfinished: string[]; machine: Machine }
interface Step {
  first: number; samples: string; motion_first: number; motion: string; serial: string; speed: number; problems: string[]
  pictures: { ref: string; at: Quantity; light: number; rows: string }[]
  parts: CodeState['parts']; ended: string | null; notes: string[]; pressed: Record<string, boolean | number>
}
type Call = (tool: string, args: object) => Promise<unknown>

export interface MachineState {
  machine: Machine; code: CodeState; problems: string[]; unfinished: string[]
  /** What joints operate now: true for a pressed switch. */
  pressed: Record<string, boolean | number>
  /** The last end stops that were hit, newest first. */
  notes: string[]
}
const SERIAL = 6000 // characters that stay
const PICTURES = 400
const NOTES = 4
const TELL_MS = 200
let count = 0

/** The whole machine that keeps running on the server. This asks for what is new again and again. */
export class LiveMachine {
  /** Joints and motors, for the 3D model. */
  motion: RunFrames | null = null
  /** Voltages and currents. */
  circuit: RunFrames | null = null
  private state: MachineState | null = null
  private session: string | null = null
  private stopped = false
  private changes: Change[] = []
  private text = ''
  private told = 0

  constructor(private readonly o: {
    useCode: boolean; call: Call
    onSamples: (motion: RunFrames, speed: number) => void
    /** A few times a second, for everything that isn't drawn from the samples. */
    onState: (state: MachineState) => void
    onEnd: (why: unknown) => void
    /** After it was stopped: the draft now has the switches and knobs as they were left. */
    onKept?: () => void
  }) { void this.go() }

  change(control: string, value: ControlValue, each = false): void {
    this.changes = addChange(this.changes, control, value, each)
    if (this.state) this.set({ machine: { ...this.state.machine, controls: this.state.machine.controls.map((c) => (c.id === control ? { ...c, value } : c)) } })
  }
  send(text: string): void { this.text += text }
  stop(): void {
    if (this.stopped) return
    this.stopped = true
    if (this.session) void this.o.call('machine_live_stop', { session_id: this.session, changes: this.changes }).then(() => this.o.onKept?.(), () => undefined)
  }

  private set(next: Partial<MachineState>): void {
    this.state = { ...this.state!, ...next }
    this.o.onState(this.state)
  }

  private async go(): Promise<void> {
    try {
      const made = (await this.o.call('machine_live_start', { use_code: this.o.useCode })) as Started
      this.session = made.session_id
      if (this.stopped) { this.stopped = false; this.stop(); return } // stopped while it compiled
      const id = `machine-${++count}`
      this.motion = new RunFrames(id, 'cosim', made.motion, 0, made.dt)
      this.circuit = new RunFrames(`${id}-circuit`, 'spice_tran', made.channels, 0, made.dt)
      this.set({
        machine: made.machine, problems: [], unfinished: made.unfinished, pressed: {}, notes: [],
        code: { ref: made.machine.code ?? '', serial: '', displays: made.displays, parts: [], speed: 1 },
      })
      while (!this.stopped) await this.step(made)
    } catch (e) { if (!this.stopped) { this.stop(); this.o.onEnd(e) } }
  }

  private async step(made: Started): Promise<void> {
    const { now: changes, later } = firstOf(this.changes)
    const text = this.text.slice(0, 1000)
    this.changes = later
    this.text = this.text.slice(text.length)
    const out = (await this.o.call('machine_live_step', { session_id: made.session_id, changes, text: text || null })) as Step
    if (this.stopped) return
    const { motion, circuit } = this as { motion: RunFrames; circuit: RunFrames }
    const add = (to: RunFrames, first: number, kind: 'cosim' | 'spice_tran', frames: string) => {
      if (frames) to.append({ run_id: to.runId, kind, t0: first * made.dt, dt: made.dt, channels: to.channels, frames })
    }
    add(circuit, out.first, 'spice_tran', out.samples)
    add(motion, out.motion_first, 'cosim', out.motion)
    if (motion.count) this.o.onSamples(motion, out.speed)
    const old = this.state!
    const code: CodeState = {
      ...old.code, speed: out.speed, parts: out.parts, serial: (old.code.serial + out.serial).slice(-SERIAL),
      displays: out.pictures.length ? old.code.displays.map((d) => ({ ...d, pictures: [...d.pictures, ...out.pictures.filter((p) => p.ref === d.ref)].slice(-PICTURES) })) : old.code.displays,
    }
    this.state = { ...old, code, problems: out.problems, pressed: out.pressed, notes: [...out.notes.reverse(), ...old.notes].slice(0, NOTES) }
    const now = performance.now()
    if (now - this.told > TELL_MS || out.ended) { this.told = now; this.o.onState(this.state) }
    if (out.ended) { this.stopped = true; this.o.onEnd(out.ended) }
  }
}

/** What a link does, in words. */
export function linkText(link: Link): string {
  const at = (q: Quantity) => `${+q.value.toFixed(2)} ${q.unit === 'deg' ? '°' : q.unit}`
  if (link.kind === 'switch') return `pressed when ${link.joint_id} is ${link.pressed} ${at(link.at)}`
  if (link.kind === 'knob') return `turned by ${link.joint_id}, from ${at(link.at_zero)} to ${at(link.at_full)}`
  if (link.kind === 'distance') return `measures how far ${link.joint_id} is from ${at(link.at_zero)}`
  if (link.kind === 'sight' && link.direction[2] < -0.7) return `measures the height, from ${link.instance_id}`
  if (link.kind === 'sight') return `sees walls and boxes from ${link.instance_id}`
  if (link.kind === 'motion') return `feels how the machine leans and turns, on ${link.instance_id}`
  if (link.kind === 'line') return `looks for a dark line, from ${link.instance_id}`
  if (link.kind === 'angle') return `measures the angle of ${link.joint_id}`
  return `at ${at(link.at_centre)} with pulses of ${at(link.centre)}`
}
