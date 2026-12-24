/** Outlines that a person draws, in mm, with y upwards. */
export type Point = [number, number]
export interface Outline { points: Point[]; smooth: boolean }

const n = (v: number) => String(Math.round(v * 1000) / 1000)

/** The closed line through the points, as an SVG path. A smooth one passes through every point without a corner. For a part that is spun, it stays on the
 * right of the axis: a curve lies between its control points, so none of them may be on the left. It also meets the axis
 * at a right angle, or the part would have a point or a dent there. */
export function pathOf({ points, smooth }: Outline, map: (p: Point) => Point = (p) => p, spin = false): string {
  const at = points.map(map)
  if (at.length < 2) return at.length ? `M${n(at[0]![0])} ${n(at[0]![1])}` : ''
  const put = (p: Point) => `${n(p[0])} ${n(p[1])}`
  if (!smooth || at.length < 3) return `M${at.map(put).join(' L')}${at.length > 2 ? ' Z' : ''}`
  const get = (i: number) => at[(i + at.length) % at.length]!
  // Catmull-Rom: at each point the line runs parallel to the one between its neighbours.
  const curve = at.map((p, i) => {
    const [before, next, after] = [get(i - 1), get(i + 1), get(i + 2)]
    if (spin && p[0] === 0 && next[0] === 0) return i === at.length - 1 ? '' : `L${put(next)}` // Z draws the last one
    const right = (x: number) => (spin ? Math.max(0, x) : x)
    const a: Point = [right(p[0] + (next[0] - before[0]) / 6), p[1] + (next[1] - before[1]) / 6]
    const b: Point = [right(next[0] - (after[0] - p[0]) / 6), next[1] - (after[1] - p[1]) / 6]
    if (spin && p[0] === 0) [a[0], a[1]] = [next[0] / 3, p[1]]
    if (spin && next[0] === 0) [b[0], b[1]] = [p[0] / 3, next[1]]
    return `C${put(a)} ${put(b)} ${put(next)}`
  })
  return `M${put(at[0]!)} ${curve.filter(Boolean).join(' ')} Z`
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

const area = (at: Point[]) => Math.abs(at.reduce((sum, p, i) => sum + p[0] * at[(i + 1) % at.length]![1] - at[(i + 1) % at.length]![0] * p[1], 0) / 2)

function inside(at: Point[], [x, y]: Point): boolean {
  let odd = false
  at.forEach((a, i) => {
    const b = at[(i + 1) % at.length]!
    if (a[1] > y !== b[1] > y && x < a[0] + ((y - a[1]) / (b[1] - a[1])) * (b[0] - a[0])) odd = !odd
  })
  return odd
}

/** How much of `a` lies in `b`, from 0 to 1. */
function share(a: Point[], b: Point[]): number {
  const [xs, ys] = [a.map((p) => p[0]), a.map((p) => p[1])]
  const [x, y] = [Math.min(...xs), Math.min(...ys)]
  const [dx, dy] = [(Math.max(...xs) - x) / 24, (Math.max(...ys) - y) / 24]
  let [all, both] = [0, 0]
  for (let i = 0; i < 24; i++) for (let j = 0; j < 24; j++) {
    const p: Point = [x + (i + 0.5) * dx, y + (j + 0.5) * dy]
    if (inside(a, p)) { all++; if (inside(b, p)) both++ }
  }
  return all ? both / all : 0
}

export interface Layer { outline: Outline; hole: boolean }

/** The outlines from large to small, each one as material or as a hole. An outline in material is a hole, and one in a
 * hole is material again, such as the dot in a ring. One that reaches over an edge counts as what most of it lies in. */
export function layers(outlines: Outline[]): Layer[] {
  const sorted = drawable(outlines).map((outline) => ({ outline, hole: false, at: outline.points })).sort((a, b) => area(b.at) - area(a.at))
  sorted.forEach((l, n) => {
    const larger = sorted.slice(0, n).map((o) => ({ hole: o.hole, part: share(l.at, o.at) }))
    const around = larger.findLast((o) => o.part > 0.99) // the smallest one that holds all of it
    l.hole = around ? !around.hole : larger.some((o) => !o.hole && o.part >= 0.5)
  })
  return sorted.map(({ outline, hole }) => ({ outline, hole }))
}

/** The drawing as a file. Holes are white, which counts as no material. `data-width` and `data-left` say how large it is
 * without its holes, because a hole at the edge must not change the scale. */
export function toSvg(outlines: Outline[], size: number, spin = false, box?: { x: number; width: number }): string {
  const paths = layers(outlines).map(({ outline, hole }) => `<path fill="${hole ? 'white' : 'black'}" d="${pathOf(outline, ([x, y]) => [x, size - y], spin)}"/>`).join('')
  const scale = box ? ` data-width="${n(box.width)}" data-left="${n(box.x)}"` : ''
  return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${size} ${size}"${scale}>${paths}</svg>`
}
