import type { Quantity } from '@/types/forge'

/** What a display showed in a code run, from `firmware_get_display`. */
export interface Display {
  ref: string; name: string; width: number; height: number; colour: string
  /** dots: on or off. pixels, ring: each with its own colour. digits: seven segments. lamp: one light. sound: a buzzer. */
  look?: 'dots' | 'pixels' | 'ring' | 'digits' | 'lamp' | 'sound'
  pictures: Picture[]
}
export interface Picture { at: Quantity; light: number; rows: string; text?: string; hertz?: number | null }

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

/** The bytes of a picture, with zeros for what is missing. */
export function bytesOf(d: Display, picture: number | null, count: number): number[] {
  const bytes = atob(picture === null ? '' : d.pictures[picture]!.rows)
  return Array.from({ length: count }, (_, i) => bytes.charCodeAt(i) || 0)
}

/** The colour of each light. A weak one looks brighter to the eye than its number says. */
export function coloursOf(d: Display, picture: number | null): [number, number, number][] {
  const b = bytesOf(d, picture, 3 * d.width)
  const eye = (v: number) => (d.look === 'lamp' ? v : Math.round(255 * (v / 255) ** 0.45))
  return Array.from({ length: d.width }, (_, i) => [eye(b[3 * i]!), eye(b[3 * i + 1]!), eye(b[3 * i + 2]!)])
}

const NOTES = ['C', 'C♯', 'D', 'D♯', 'E', 'F', 'F♯', 'G', 'G♯', 'A', 'A♯', 'B']
/** The note nearest to a tone, such as A4 for 440 Hz. */
export function noteOf(hertz: number): string {
  const n = Math.round(12 * Math.log2(hertz / 440)) + 69
  return `${NOTES[((n % 12) + 12) % 12]}${Math.floor(n / 12) - 1}`
}
