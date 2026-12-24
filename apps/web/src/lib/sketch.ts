/** Outlines that a person draws, in mm, with y upwards. */
export type Point = [number, number]
export interface Outline { points: Point[]; smooth: boolean }

const n = (v: number) => String(Math.round(v * 1000) / 1000)

/** The closed line through the points, as an SVG path. A smooth one passes through every point without a corner. */
export function pathOf({ points, smooth }: Outline, map: (p: Point) => Point = (p) => p): string {
  const at = points.map(map)
  if (at.length < 2) return at.length ? `M${n(at[0]![0])} ${n(at[0]![1])}` : ''
  const put = (p: Point) => `${n(p[0])} ${n(p[1])}`
  if (!smooth || at.length < 3) return `M${at.map(put).join(' L')}${at.length > 2 ? ' Z' : ''}`
  const get = (i: number) => at[(i + at.length) % at.length]!
  // Catmull-Rom: at each point the line runs parallel to the one between its neighbours.
  const curve = at.map((p, i) => {
    const [before, next, after] = [get(i - 1), get(i + 1), get(i + 2)]
    const a: Point = [p[0] + (next[0] - before[0]) / 6, p[1] + (next[1] - before[1]) / 6]
    const b: Point = [next[0] - (after[0] - p[0]) / 6, next[1] - (after[1] - p[1]) / 6]
    return `C${put(a)} ${put(b)} ${put(next)}`
  })
  return `M${put(at[0]!)} ${curve.join(' ')} Z`
}

const side = (a: Point, b: Point, c: Point) => (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])

/** Whether the line crosses itself, which no solid part can. Between the points of a smooth line this is an estimate. */
export function crosses({ points }: Outline): boolean {
  const count = points.length
  for (let i = 0; i < count; i++) for (let j = i + 1; j < count; j++) {
    if (j === i + 1 || (i === 0 && j === count - 1)) continue
    const [a, b, c, d] = [points[i]!, points[(i + 1) % count]!, points[j]!, points[(j + 1) % count]!]
    if (side(a, b, c) * side(a, b, d) < 0 && side(c, d, a) * side(c, d, b) < 0) return true
  }
  return false
}

/** Where a new point goes that is `near` to the line: between which two, or null if it is further away. */
export function between({ points }: Outline, p: Point, near: number): number | null {
  let best: [number, number] | null = null
  points.forEach((a, i) => {
    if (points.length < 3 && i === points.length - 1) return
    const b = points[(i + 1) % points.length]!
    const [dx, dy] = [b[0] - a[0], b[1] - a[1]]
    const t = Math.max(0, Math.min(1, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / (dx * dx + dy * dy || 1)))
    const far = Math.hypot(a[0] + t * dx - p[0], a[1] + t * dy - p[1])
    if (far <= near && (!best || far < best[0])) best = [far, i + 1]
  })
  return best ? (best as [number, number])[1] : null
}

export const drawable = (outlines: Outline[]): Outline[] => outlines.filter((o) => o.points.length >= 3)

/** The drawing as a file: lines only, so that one inside another is a hole. */
export function toSvg(outlines: Outline[], size: number): string {
  const paths = drawable(outlines).map((o) => `<path d="${pathOf(o, ([x, y]) => [x, size - y])}"/>`).join('')
  return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${size} ${size}"><g fill="none" stroke="black">${paths}</g></svg>`
}
