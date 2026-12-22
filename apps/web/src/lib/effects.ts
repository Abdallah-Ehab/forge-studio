import type { Circuit } from '@/types/forge'
import { useEffect, useRef, useState, useSyncExternalStore } from 'react'

/** Full: everything. Few: things fade in, but nothing flies or sweeps. None: no movement at all. */
export type Effects = 'full' | 'few' | 'none'

const KEY = 'forge.effects'
const listeners = new Set<() => void>()
const isEffects = (v: unknown): v is Effects => v === 'full' || v === 'few' || v === 'none'

function initial(): Effects {
  try {
    const saved = localStorage.getItem(KEY)
    if (isEffects(saved)) return saved
  } catch { /* private window */ }
  return typeof matchMedia === 'function' && matchMedia('(prefers-reduced-motion: reduce)').matches ? 'few' : 'full'
}

let current = initial()
const show = () => { if (typeof document !== 'undefined') document.documentElement.dataset.effects = current } // styles.css reads it
show()

export function setEffects(v: Effects): void {
  current = v
  try { localStorage.setItem(KEY, v) } catch { /* it just isn't kept */ }
  show()
  listeners.forEach((l) => l())
}
export const useEffects = (): Effects =>
  useSyncExternalStore((l) => { listeners.add(l); return () => { listeners.delete(l) } }, () => current)

/** A number that goes up when `time` (ms) is set to a moment that has just happened, and 0 before that. */
export function useMoment(time: number | undefined): number {
  const [count, setCount] = useState(0)
  const seen = useRef<number | undefined>(undefined)
  useEffect(() => {
    if (time === undefined || time === seen.current) return
    seen.current = time
    if (Date.now() - time < 2000) setCount((n) => n + 1)
  }, [time])
  return count
}

export const clamp01 = (v: number): number => Math.min(1, Math.max(0, v))
export const easeOut = (v: number): number => 1 - (1 - clamp01(v)) ** 3

/** When each new part and wire of a circuit appears, in seconds. A wire waits for the new parts at its ends. */
export function buildTimes(parts: { ref: string; x: number; y: number }[], nets: { name: string; refs: string[] }[]): { parts: Map<string, number>; nets: Map<string, number>; total: number } {
  const order = [...parts].sort((a, b) => a.x - b.x || a.y - b.y)
  const step = Math.min(0.16, 1.4 / Math.max(1, order.length))
  const at = new Map(order.map((p, i) => [p.ref, i * step]))
  const wires = new Map(nets.map((n) => [n.name, Math.max(0, ...n.refs.flatMap((r) => (at.has(r) ? [at.get(r)! + 0.35] : [])))]))
  return { parts: at, nets: wires, total: Math.max(0.6, ...at.values(), ...wires.values()) + 0.8 }
}

const SEEN = 'forge.seen'
/** Whether this browser has shown exactly these parts and wires of the project before. From now on, it has. */
export function seenBefore(projectId: string, circuit: Circuit): boolean {
  const text = JSON.stringify([circuit.components.map((c) => [c.ref, c.component_id]), circuit.nets.map((n) => [n.name, n.pins.map((p) => `${p.ref}.${p.pin}`)])])
  let hash = 5381
  for (let i = 0; i < text.length; i++) hash = ((hash * 33) ^ text.charCodeAt(i)) >>> 0
  try {
    const all = JSON.parse(localStorage.getItem(SEEN) ?? '{}') as Record<string, number>
    if (all[projectId] === hash) return true
    localStorage.setItem(SEEN, JSON.stringify({ ...all, [projectId]: hash }))
    return false
  } catch { return true } // private window: better no animation than one every time
}
