import type { Quantity, Scalar } from '@/types/forge'

const PREFIXES: [number, string][] = [
  [1e6, 'M'], [1e3, 'k'], [1, ''], [1e-3, 'm'], [1e-6, 'µ'], [1e-9, 'n'], [1e-12, 'p'],
]

/** Fixed significant digits without exponent notation, so readouts don't jitter in width. */
export function sig(v: number, digits = 3): string {
  if (!Number.isFinite(v)) return '--'
  if (v === 0) return '0'
  const places = Math.max(0, Math.min(9, digits - 1 - Math.floor(Math.log10(Math.abs(v)))))
  return v.toFixed(places)
}

/** SI-prefixed reading for a value in a base unit (V, A, W, s, N·m). */
export function si(v: number, unit: string, digits = 3): string {
  if (!Number.isFinite(v)) return `-- ${unit}`
  if (unit === '°') return `${sig(Math.abs(v) < 1e-3 ? 0 : v, digits)}°`
  const a = Math.abs(v)
  if (a < 1e-12) return `0 ${unit}`
  const [scale, prefix] = PREFIXES.find(([s]) => a >= s * 0.9995) ?? PREFIXES[PREFIXES.length - 1]!
  return `${sig(v / scale, digits)} ${prefix}${unit}`
}

const PRETTY: Record<string, string> = {
  'N*m': 'N·m', 'mN*m': 'mN·m', 'kg*cm': 'kg·cm', 'mA*h': 'mAh', ohm: 'Ω', kohm: 'kΩ', degree: '°', deg: '°', 'deg/s': '°/s', 'degree/s': '°/s',
  'degree/second': '°/s', 'cm^3': 'cm³', 'mm^3': 'mm³', 'mm**3': 'mm³', uF: 'µF', dimensionless: '', degC: '°C', percent: '%', lx: 'lx',
}
export function prettyUnit(u: string): string {
  return PRETTY[u] ?? u.replace(/\s*\*\s*/g, '·')
}

export function isQuantity(v: unknown): v is Quantity {
  return typeof v === 'object' && v !== null && 'unit' in v && typeof (v as { value?: unknown }).value === 'number' // a point in space has three
}

export function fmtQuantity(q: Quantity): string {
  const u = prettyUnit(q.unit)
  const n = String(Number(q.value.toPrecision(4)))
  return u.startsWith('°') || u === '' ? `${n}${u}` : `${n} ${u}`
}

export function fmtScalar(v: Scalar): string {
  if (isQuantity(v)) return fmtQuantity(v)
  if (typeof v === 'boolean') return v ? 'Yes' : 'No'
  return typeof v === 'number' ? String(Number(v.toPrecision(4))) : v
}

/** "250 mA" -> Quantity. The server validates the unit; this only splits the text. */
export function parseQuantity(text: string): Quantity | null {
  const m = /^\s*([+-]?\d*\.?\d+(?:[eE][+-]?\d+)?)\s*(\S.*?)\s*$/.exec(text)
  if (!m) return null
  const unit = m[2]!.replaceAll('·', '*').replaceAll('Ω', 'ohm').replaceAll('µ', 'u').replace(/^°/, 'deg')
  return { value: Number(m[1]), unit }
}

const TO_BASE: Record<string, number> = {
  m: 1, mm: 1e-3, cm: 1e-2, um: 1e-6, in: 0.0254,
  meter: 1, metre: 1, millimeter: 1e-3, centimeter: 1e-2,
  N: 1, mN: 1e-3, kN: 1e3, newton: 1,
  'm/s': 1, 'km/h': 1 / 3.6,
  rad: 1, deg: Math.PI / 180, degree: Math.PI / 180, radian: 1,
  s: 1, ms: 1e-3, us: 1e-6,
  kg: 1, g: 1e-3, mg: 1e-6, gram: 1e-3, kilogram: 1,
}
/** Length, force, angle, time or mass in m, N, rad, s or kg. Unknown units return NaN rather than a wrong number. */
export function toBase(q: Quantity | number): number {
  return typeof q === 'number' ? q : q.value * (TO_BASE[q.unit] ?? NaN)
}
