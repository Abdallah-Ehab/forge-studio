import { describe, expect, it } from 'vitest'
import { between, crosses, layers, pathOf, toSvg, type Outline } from '@/lib/sketch'

const square: Outline = { points: [[0, 0], [10, 0], [10, 10], [0, 10]], smooth: false }

describe('drawing an outline', () => {
  it('closes the line, straight or smooth', () => {
    expect(pathOf(square)).toBe('M0 0 L10 0 L10 10 L0 10 Z')
    const smooth = pathOf({ ...square, smooth: true })
    expect(smooth.startsWith('M0 0 C1.667 -1.667 8.333 -1.667 10 0 C')).toBe(true)
    expect(smooth.endsWith('0 0 Z')).toBe(true)
  })
  it('turns y around for the file', () => {
    expect(toSvg([square, { points: [[1, 1]], smooth: false }], 20)).toContain('<path fill="black" d="M0 20 L10 20 L10 10 L0 10 Z"/></svg>')
  })
  it('sees a line that crosses itself', () => {
    expect(crosses(square)).toBe(false)
    expect(crosses({ points: [[0, 0], [10, 10], [10, 0], [0, 10]], smooth: false })).toBe(true)
  })
  it('puts a new point into the nearest side', () => {
    expect(between(square, [5, 0.4], 1)).toBe(1)
    expect(between(square, [0.2, 5], 1)).toBe(4) // the side that closes it
    expect(between(square, [5, 5], 1)).toBeNull()
    expect(between({ points: [[0, 0], [10, 0]], smooth: false }, [5, 0], 1)).toBe(1)
  })
  it('keeps a spun line on its side of the axis, and meets that at a right angle', () => {
    const bowl: Outline = { points: [[0, 0], [30, 0], [40, 40], [36, 40], [26, 6], [0, 6]], smooth: true }
    const line = pathOf(bowl, undefined, true)
    expect(pathOf(bowl)).toContain('-') // without the axis it goes to the left of it
    expect(line.startsWith('M0 0 C10 0 ')).toBe(true)
    expect(line.endsWith(' 6 0 6 Z')).toBe(true)
    expect([...line.matchAll(/(-?[\d.]+) -?[\d.]+/g)].every((m) => Number(m[1]) >= 0)).toBe(true)
  })
  it('knows holes, also when they overlap or reach over the edge', () => {
    const r = (x: number, y: number, x2: number, y2: number): Outline => ({ points: [[x, y], [x2, y], [x2, y2], [x, y2]], smooth: false })
    const kinds = (...o: Outline[]) => layers(o).map((l) => l.hole)
    expect(kinds(r(45, 45, 55, 55), r(10, 10, 90, 90), r(20, 20, 80, 80))).toEqual([false, true, false]) // an island
    expect(kinds(r(10, 10, 90, 90), r(20, 20, 60, 60), r(30, 30, 75, 55))).toEqual([false, true, true])
    expect(kinds(r(10, 10, 90, 90), r(70, 40, 98, 60))).toEqual([false, true])
    expect(kinds(r(10, 10, 50, 50), r(45, 20, 90, 40))).toEqual([false, false]) // mostly outside: a piece more
    expect(toSvg([r(10, 10, 90, 90)], 100, false, { x: 10, width: 80 })).toContain('data-width="80" data-left="10"')
  })
})
