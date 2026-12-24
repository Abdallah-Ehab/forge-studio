import { expect, test } from 'vitest'
import { pictureAt, pixels, type Display } from '@/lib/displays'

const at = (value: number, rows: string) => ({ at: { value, unit: 's' }, light: 1, rows })
const d: Display = { ref: 'DS1', name: 'LED matrix', width: 8, height: 2, colour: 'red', pictures: [at(0.5, btoa('\x81\x01')), at(1, ''), at(2, btoa('\xff\x00'))] }

test('a picture stays until the next one', () => {
  expect([0, 0.499, 0.5, 0.99, 1, 1.5, 2, 99].map((t) => pictureAt(d, t))).toEqual([null, null, 0, 0, 1, 1, 2, 2])
  expect(pictureAt({ ...d, pictures: [] }, 1)).toBeNull()
})

test('the first bit is the left pixel', () => {
  const lit = (picture: number | null) => pixels(d, picture).flatMap((on, i) => (on ? [i] : []))
  expect(lit(0)).toEqual([0, 7, 15])
  expect(lit(1)).toEqual([]) // dark
  expect(lit(null)).toEqual([])
  expect(lit(2)).toEqual([0, 1, 2, 3, 4, 5, 6, 7])
})
