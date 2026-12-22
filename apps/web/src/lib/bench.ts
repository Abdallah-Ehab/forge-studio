import type { Circuit, EventPayloads, Quantity, SimCheck } from '@/types/forge'

export interface PinSetting { level: 'off' | 'low' | 'high' | 'pwm'; duty: number; frequency: Quantity }
export type ControlValue = boolean | number | PinSetting
export interface Control {
  id: string; ref: string; label: string; kind: 'switch' | 'button' | 'slider' | 'pin'; value: ControlValue
  minimum: number | null; maximum: number | null; unit: string; names: [string, string] | null
}
export interface Bench { circuit: Circuit; controls: Control[]; duration: Quantity; design_changed: boolean }
export interface BenchRun {
  bench: Bench; error: string | null; problems: string[]; checks: SimCheck[]
  levels: { channel: string; final: Quantity; peak: Quantity }[]
  assumptions: string[]; changed_at: Quantity | null; frames: EventPayloads['sim.frame_batch'][]
}

/** The newest value of every control that waits to be sent. */
export type Pending = Map<string, ControlValue>

/** What the user has set, even if the server hasn't answered yet. */
export function withPending(bench: Bench, pending: Pending): Bench {
  if (!pending.size) return bench
  const controls = bench.controls.map((c) => (pending.has(c.id) ? { ...c, value: pending.get(c.id)! } : c))
  const active = new Map(controls.filter((c) => c.kind === 'switch' || c.kind === 'button').map((c) => [c.ref, c.value === true]))
  const components = bench.circuit.components.map((c) =>
    active.has(c.ref) && c.params.active !== active.get(c.ref) ? { ...c, params: { ...c.params, active: active.get(c.ref)! } } : c)
  return { ...bench, controls, circuit: { ...bench.circuit, components } }
}

/** Scales only grow while the user plays, so that more current also looks like more. */
export interface Scales { volts: [number, number]; amps: number; watts: number }
export function grow(old: Scales | null, levels: BenchRun['levels'], watts: number): Scales {
  const volts = levels.filter((l) => l.channel.startsWith('V')).map((l) => l.final.value)
  const amps = levels.filter((l) => l.channel.startsWith('I')).map((l) => Math.abs(l.final.value))
  return {
    volts: [Math.min(0, old?.volts[0] ?? 0, ...volts), Math.max(1, old?.volts[1] ?? 0, ...volts)],
    amps: Math.max(1e-6, old?.amps ?? 0, ...amps),
    watts: Math.max(1e-9, old?.watts ?? 0, watts),
  }
}
