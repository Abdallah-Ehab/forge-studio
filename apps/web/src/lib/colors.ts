// Data colours. The categorical set was checked for colour-vision separation on the screen surface; the closest pair
// is only just distinct, so every trace also has a direct label.
export const SCREEN = '#061018'
export const TRACES = ['#b8920a', '#1f9fc4', '#d0569c', '#3f9d57'] as const

const lerp = (a: number, b: number, t: number): number => Math.round(a + (b - a) * t)

/** One hue, dark to light: 0 V reads as quiet, the top of the range as bright. */
const VOLT = Array.from({ length: 64 }, (_, i) => {
  const t = i / 63
  const [a, b, u] = t < 0.5 ? [[38, 74, 88], [38, 140, 176], t * 2] as const : [[38, 140, 176], [150, 230, 255], t * 2 - 1] as const
  return `rgb(${lerp(a[0], b[0], u)},${lerp(a[1], b[1], u)},${lerp(a[2], b[2], u)})`
})
export function voltColor(v: number, lo: number, hi: number): string {
  if (!Number.isFinite(v)) return '#356073'
  const t = hi > lo ? (v - lo) / (hi - lo) : 0
  return VOLT[Math.max(0, Math.min(63, Math.round(t * 63)))]!
}
export const voltGradient = `linear-gradient(90deg, ${[0, 21, 42, 63].map((i) => VOLT[i]).join(',')})`
