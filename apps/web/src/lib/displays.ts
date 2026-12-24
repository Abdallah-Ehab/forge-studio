import type { Quantity } from '@/types/forge'

/** What a display showed in a code run, from `firmware_get_display`. */
export interface Display {
  ref: string; name: string; width: number; height: number; colour: string
  pictures: { at: Quantity; light: number; rows: string }[]
}

/** The picture at a time in seconds: each one stays until the next. Null before the first, when the display is dark. */
export function pictureAt(d: Display, t: number): number | null {
  let [low, high] = [-1, d.pictures.length - 1]
  while (low < high) {
    const middle = Math.floor((low + high + 1) / 2)
    if (d.pictures[middle]!.at.value <= t + 1e-9) low = middle
    else high = middle - 1
  }
  return low < 0 ? null : low
}

/** The pixels that are lit, row by row. */
export function pixels(d: Display, picture: number | null): boolean[] {
  const rows = picture === null ? '' : d.pictures[picture]!.rows
  const bytes = atob(rows)
  return Array.from({ length: d.width * d.height }, (_, i) => ((bytes.charCodeAt(i >> 3) >> (7 - (i & 7))) & 1) === 1)
}
