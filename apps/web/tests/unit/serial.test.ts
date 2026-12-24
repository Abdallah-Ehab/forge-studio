import { expect, test } from 'vitest'
import { seriesOf } from '@/lib/serial'

const lines = (n: number, line: (i: number) => string) => Array.from({ length: n }, (_, i) => `${line(i)}\n`).join('')

test('reads numbers with names, units and different separators', () => {
  expect(seriesOf(lines(6, (i) => `${i}.5`))).toEqual({ names: ['Value'], rows: [[0.5], [1.5], [2.5], [3.5], [4.5], [5.5]] })
  expect(seriesOf(lines(5, (i) => `${i}, ${-i}`))?.rows[2]).toEqual([2, -2])
  expect(seriesOf(lines(5, (i) => `temp: ${20 + i} C, light: ${i * 10}`))).toMatchObject({ names: ['temp', 'light'], rows: expect.arrayContaining([[24, 40]]) })
  expect(seriesOf(lines(5, (i) => `x=${i}\ty=1e3`))).toMatchObject({ names: ['x', 'y'] })
  expect(seriesOf(lines(5, (i) => `Distance: ${i}.2 cm`))).toMatchObject({ names: ['Distance'] })
})

test('words, few numbers and half a line make no graph', () => {
  expect(seriesOf('')).toBeNull()
  expect(seriesOf(lines(9, () => 'opening'))).toBeNull()
  expect(seriesOf(lines(4, (i) => `${i}`))).toBeNull()
  expect(seriesOf(lines(9, (i) => (i % 3 ? 'open the door' : `${i}`)))).toBeNull()
  expect(seriesOf(`ready\n${lines(5, (i) => `${i}`)}7`)?.rows).toHaveLength(5)
})
