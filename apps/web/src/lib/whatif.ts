import type { Circuit, Quantity } from '@/types/forge'
import { parseValue, type Control } from './bench'
import { isQuantity, prettyUnit, sig, si } from './units'

export interface Seen { channel: string; average: number; lowest: number; highest: number; unit: string }
export interface Tried { value: number; error: string | null; seen: Seen[]; problems: string[] }
export interface Sweep { vary: string; unit: string; now: number; logarithmic: boolean; tried: Tried[]; fine: number[]; assumptions: string[] }
export interface Spread {
  varied: string[]; runs: number; always: string[]; sometimes: string[]; assumptions: string[]
  signals: { channel: string; unit: string; normal: number; lowest: number; highest: number; most: string | null; share: number }[]
}

/** Something whose value can be tried: a part with a value, or a slider that the circuit notices. */
export type Choice = { id: string; label: string; low: string; high: string } & ({ kind: 'resistor' | 'capacitor' | 'inductor'; unit: string } | { kind: 'slider'; unit: string; min: number; max: number })

const KINDS = [[/ohm$/, 'resistor'], [/F$/, 'capacitor'], [/H$/, 'inductor']] as const
const tidy = (v: number) => String(Number(v.toPrecision(2)))

export function choices(circuit: Circuit, controls: Control[], valueOf: (ref: string) => unknown): Choice[] {
  const parts = circuit.components.flatMap((c): Choice[] => {
    const value = valueOf(c.ref)
    const kind = isQuantity(value) ? KINDS.find(([unit]) => unit.test(value.unit))?.[1] : undefined
    if (!isQuantity(value) || !kind) return []
    const text = (v: number) => `${tidy(v)} ${prettyUnit(value.unit)}`
    return [{ id: c.ref, kind, unit: value.unit, label: `${c.ref}, ${text(value.value)}`, low: text(value.value / 4), high: text(value.value * 4) }]
  })
  const sliders = controls.flatMap((c): Choice[] => (c.kind !== 'slider' || c.reading || c.minimum == null || c.maximum == null ? []
    : [{ id: c.id, kind: 'slider', unit: c.unit ?? '', label: `${c.ref} ${c.label}`, min: c.minimum, max: c.maximum, low: tidy(c.minimum), high: tidy(c.maximum) }]))
  return [...parts, ...sliders]
}

/** Both ends in the same unit, or what is wrong with them. */
export function range(choice: Choice, low: string, high: string): { low: number; high: number; unit: string } | string {
  if (choice.kind === 'slider') {
    const [a, b] = [low, high].map((t) => (t.trim() ? Number(t.replace(',', '.').replace(/[^\d.eE+-]+$/, '')) : NaN)) as [number, number]
    if (!Number.isFinite(a) || !Number.isFinite(b)) return 'Write two numbers.'
    if (a < choice.min || b > choice.max) return `It goes from ${tidy(choice.min)} to ${tidy(choice.max)} ${prettyUnit(choice.unit)}.`.replace(' .', '.')
    return a < b ? { low: a, high: b, unit: choice.unit } : 'The first value must be the smaller one.'
  }
  const [a, b] = [parseValue(low, choice.kind), parseValue(high, choice.kind)]
  if (!a || !b) return `Write them like ${{ resistor: '220 and 4.7k', capacitor: '100n and 10 uF', inductor: '33u and 1 mH' }[choice.kind]}.`
  const base = { resistor: 'ohm', capacitor: 'F', inductor: 'H' }[choice.kind]
  const [x, y] = [plain(a), plain(b)]
  return x < y ? { low: x, high: y, unit: base } : 'The first value must be the smaller one.'
}

const SCALE: Record<string, number> = { p: 1e-12, n: 1e-9, u: 1e-6, m: 1e-3, k: 1e3, M: 1e6 }
const plain = (q: Quantity) => Number((q.value * (/^[pnumkM](ohm|F|H)$/.test(q.unit) ? SCALE[q.unit[0]!]! : 1)).toPrecision(12))

/** A tried value in words: 330 Ω, 4.7 µF or 0.35. */
export const valueText = (v: number, unit: string): string => (['ohm', 'F', 'H'].includes(unit) ? si(v, prettyUnit(unit)) : `${sig(v)} ${prettyUnit(unit)}`.trim())
/** The same as a quantity that a part can have, without endless zeros. */
export function asValue(v: number, unit: string): Quantity {
  const [prefix, scale] = Object.entries({ M: 1e6, k: 1e3, '': 1, m: 1e-3, u: 1e-6, n: 1e-9, p: 1e-12 }).find(([p, s]) => v >= s * 0.9995 && !(unit === 'F' && p === 'm')) ?? ['p', 1e-12]
  return { value: Number((v / scale).toPrecision(4)), unit: `${prefix}${unit}` }
}

/** What a result depends on: everything but the drawing, and `except` (the value that was varied). */
export function essence(circuit: Circuit, except = ''): string {
  const [ref, name] = except.split('.')
  return JSON.stringify([
    circuit.components.map((c) => [c.ref, c.component_id, c.ref === ref && !name ? null : c.value,
      Object.entries(c.params ?? {}).filter(([k]) => !(c.ref === ref && k === name))]),
    circuit.nets.map((n) => [n.name, n.pins.map((p) => `${p.ref}.${p.pin}`)]),
  ])
}
