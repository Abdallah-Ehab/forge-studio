import { useCallback, useState } from 'react'
import { stepKey, type BreadboardPlan } from './breadboard'

export interface Need { name: string; quantity: number; detail: string; link: string | null; unverified: boolean }
export interface WireEnd { ref: string; part: string; pin: string; note: string }
export interface Wire { net: string; color: string; a: WireEnd; b: WireEnd }
export interface Guide {
  title: string; description: string; final: boolean; buy: Need[]; print: Need[]; wires: Wire[]
  breadboard: BreadboardPlan | null
  steps: { title: string; text: string[]; picture: string | null }[]
  code: { ref: string; board: string; path: string }[]
  first_test: string[]
  verdicts: { requirement: string; text: string; state: 'passed' | 'failed' | 'not_checked' }[]
  file: string
}

/** What a tick belongs to. It names the thing and not its place, so ticks survive when something is added before it. */
export const keys = {
  need: (kind: 'buy' | 'print', n: Need) => `${kind}:${n.name}:${n.detail.split('. ')[0]}:${n.quantity}`,
  wire: (w: Wire) => `wire:${w.a.ref}.${w.a.pin}-${w.b.ref}.${w.b.pin}`,
  step: (s: Guide['steps'][number]) => `step:${s.title}:${s.text.join('|')}`,
  code: (c: Guide['code'][number]) => `code:${c.ref}`,
  test: (t: string) => `test:${t}`,
}
/** `asList`: the wires from part to part, although there is a plan for a breadboard. */
export const allKeys = (g: Guide, asList = false): string[] => [
  ...g.buy.map((n) => keys.need('buy', n)), ...g.print.map((n) => keys.need('print', n)), ...g.steps.map(keys.step), ...(g.breadboard && !asList ? g.breadboard.steps.map(stepKey) : g.wires.map(keys.wire)),
  ...g.code.map(keys.code), ...g.first_test.map(keys.test),
]

const place = (project: string) => `forge:guide:${project}`
export function savedTicks(project: string): Set<string> {
  try {
    const list = JSON.parse(localStorage.getItem(place(project)) ?? '[]') as unknown
    return new Set(Array.isArray(list) ? list.filter((x): x is string => typeof x === 'string') : [])
  } catch { return new Set() }
}
export function saveTicks(project: string, ticks: ReadonlySet<string>): void {
  try { localStorage.setItem(place(project), JSON.stringify([...ticks])) } catch { /* then they last until the page is closed */ }
}

/** What the user has done already. The guide and the breadboard share it. */
export function useTicks(project: string): [ReadonlySet<string>, (key: string) => void] {
  const [ticks, setTicks] = useState(() => savedTicks(project))
  const toggle = useCallback((key: string) => setTicks((old) => {
    const next = new Set(old)
    if (!next.delete(key)) next.add(key)
    saveTicks(project, next)
    return next
  }), [project])
  return [ticks, toggle]
}
