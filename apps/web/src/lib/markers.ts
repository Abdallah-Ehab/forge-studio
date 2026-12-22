import type { SimMarker } from '@/types/forge'
import type { RunFrames } from './frames'

export const markerTime = (m: SimMarker): number => (m.t.unit === 'ms' ? m.t.value / 1000 : m.t.value)

/**
 * When to show a marker's message. A stall is marked where the joint last made progress, and the needed torque can pass
 * the motor's limit a little later. Waiting for that keeps the message and the torque gauge in agreement.
 */
export function shownFrom(m: SimMarker, frames: RunFrames | undefined): number {
  const start = markerTime(m)
  const need = frames?.index.get(`tau_req(${m.ref})`)
  const limit = frames?.index.get(`tau_avail(${m.ref})`)
  if (m.kind !== 'stall' || !frames || need === undefined || limit === undefined) return start
  const over = (t: number) => Math.abs(frames.at(need, t)) > frames.at(limit, t)
  if (over(start)) return start
  for (let i = Math.ceil(start / frames.dt); i < frames.count; i++) if (over(i * frames.dt)) return i * frames.dt
  return start
}
