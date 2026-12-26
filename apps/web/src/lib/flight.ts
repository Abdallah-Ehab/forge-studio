// A machine that flies, from `machine_get`: whether it can, where a run has it, and the sticks of its remote control.
import { Euler, Matrix4, Quaternion, Vector3 } from 'three'
import type { Quantity } from '@/types/forge'
import type { Control } from './bench'
import type { RunFrames } from './frames'

export interface RotorCheck { joint_id: string; motor: string; share: Quantity; throttle: number; current: Quantity; most: Quantity }
export interface FlyCheck {
  verdict: 'yes' | 'barely' | 'no' | 'unknown'; says: string; mass: Quantity; push: Quantity | null; ratio: number | null
  throttle: number | null; current: Quantity | null; time: Quantity | null; rotors: RotorCheck[]; problems: string[]
}
export interface FlightOut {
  flight: { rotors: { joint_id: string; propeller: string; kind: 'ccw' | 'cw' }[]; wind_x: Quantity; wind_y: Quantity }
  works: boolean; check: FlyCheck | null; controls: string[]
}
export const FLIGHT_BACK = 'flight:restart'
export const WINDS = ['flight:wind_x', 'flight:wind_y'] as const

export interface Place { x: number; y: number; up: number; turned: number; leans: number; matrix: Matrix4 }

/** Where a run has the machine in the air at a time: in m from where it stood, and in radians. The matrix is for the scene, where y is up. */
export function flownTo(run: RunFrames, t: number): Place | null {
  if (!run.count || !run.index.has('flight(x)')) return null
  const [x, y, up, w, a, b, c] = ['x', 'y', 'z', 'qw', 'qx', 'qy', 'qz'].map((k) => run.value(`flight(${k})`, t)) as [number, number, number, number, number, number, number]
  if (![x, y, up, w, a, b, c].every(Number.isFinite)) return null
  const q = new Quaternion(a, c, -b, w).normalize()
  const top = new Vector3(0, 1, 0).applyQuaternion(q)
  return {
    x, y, up, turned: new Euler().setFromQuaternion(q, 'YXZ').y, leans: Math.acos(Math.min(1, Math.max(-1, top.y))),
    matrix: new Matrix4().compose(new Vector3(x, up, -y), q, new Vector3(1, 1, 1)),
  }
}

/** The controls of a remote control with two sticks. */
export interface Sticks { ref: string; roll: Control; pitch: Control; throttle: Control; yaw: Control; switchA: Control | null; knob: Control | null }
export function sticksOf(controls: Control[]): Sticks[] {
  return [...new Set(controls.map((c) => c.ref))].flatMap((ref) => {
    const of = (name: string) => controls.find((c) => c.id === `${ref}.${name}`)
    const [roll, pitch, throttle, yaw] = [of('roll'), of('pitch'), of('throttle'), of('yaw')]
    return roll && pitch && throttle && yaw ? [{ ref, roll, pitch, throttle, yaw, switchA: of('switch_a') ?? null, knob: of('knob') ?? null }] : []
  })
}
/** What puts a remote control down: motors off, and every stick at rest. Otherwise the next start finds the switch on. */
export function atRest(sticks: Sticks[]): [control: string, value: number][] {
  return sticks.flatMap((s) => [[s.switchA, 0], [s.throttle, 0], [s.roll, 0.5], [s.pitch, 0.5], [s.yaw, 0.5]] as [Control | null, number][])
    .flatMap(([c, at]) => (c && c.value !== valueAt(c, at) ? [[c.id, valueAt(c, at)] as [string, number]] : []))
}
const share = (c: Control) => ((c.value as number) - c.minimum!) / (c.maximum! - c.minimum!)
/** Where a stick stands, from 0 to 1 to the right and upwards. */
export const stands = (across: Control, along: Control): [number, number] => [share(across), share(along)]
/** The value for a place on its way, from 0 to 1. */
export const valueAt = (c: Control, at: number): number => Math.round(c.minimum! + Math.min(1, Math.max(0, at)) * (c.maximum! - c.minimum!))
