import type { Gate, Scalar } from '@/types/forge'
import { humanize } from './labels'
import { isQuantity, parseQuantity, prettyUnit } from './units'

export interface Dimension {
  name: string; kind: 'length' | 'angle' | 'number' | 'integer' | 'boolean' | 'text'; value: Scalar
  /** Limits in the unit of `value`. */
  minimum: number | null; above_minimum: boolean; maximum: number | null; choices: string[] | null
}
export interface Lock { reason: string; reopen: Gate | null }
export interface Dimensions {
  part_id: string; name: string; fixed: string | null; locked: Lock | null; dimensions: Dimension[]; notes: string[]; used: number
}

/** What stands in the field: the number alone, because the unit is next to it. */
export const fieldText = (v: Scalar): string => (isQuantity(v) ? String(Number(v.value.toPrecision(12))) : String(v))

/** The typed text as a value of the same kind, or null if it can't be read. Limits are left to the server. */
export function readField(d: Dimension, text: string): Scalar | null {
  if (d.kind === 'text') return text
  if (d.kind === 'boolean') return text === 'true'
  const plain = text.trim().replace(/^([+-]?\d*),(\d+)/, '$1.$2')
  if (/^[+-]?(\d+\.?\d*|\.\d+)$/.test(plain)) return isQuantity(d.value) ? { value: Number(plain), unit: d.value.unit } : Number(plain)
  return isQuantity(d.value) ? parseQuantity(plain) : null // "1 in"
}

/** "more than 0 mm", "14.5 to 30°" */
export function limitText(d: Dimension): string | null {
  const unit = isQuantity(d.value) ? prettyUnit(d.value.unit) : ''
  const end = unit && !unit.startsWith('°') ? ` ${unit}` : unit
  if (d.minimum !== null && d.maximum !== null) return `${d.minimum} to ${d.maximum}${end}`
  if (d.minimum !== null) return `${d.above_minimum ? 'more than' : 'at least'} ${d.minimum}${end}`
  return d.maximum !== null ? `at most ${d.maximum}${end}` : null
}

/** Shows names as they stand next to the fields: "corner_radius" -> "corner radius". */
export function plainNames(text: string, dimensions: Dimension[]): string {
  const names = dimensions.map((d) => d.name).filter((n) => n.includes('_')).sort((a, b) => b.length - a.length)
  const plain = names.reduce((t, n) => t.replaceAll(n, humanize(n).toLowerCase()), text)
  return plain.charAt(0).toUpperCase() + plain.slice(1)
}
