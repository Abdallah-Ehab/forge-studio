import { describe, expect, it } from 'vitest'
import { between, crosses, pathOf, toSvg, type Outline } from '@/lib/sketch'

const square: Outline = { points: [[0, 0], [10, 0], [10, 10], [0, 10]], smooth: false }

describe('drawing an outline', () => {
  it('closes the line, straight or smooth', () => {
    expect(pathOf(square)).toBe('M0 0 L10 0 L10 10 L0 10 Z')
    const smooth = pathOf({ ...square, smooth: true })
    expect(smooth.startsWith('M0 0 C1.667 -1.667 8.333 -1.667 10 0 C')).toBe(true)
    expect(smooth.endsWith('0 0 Z')).toBe(true)
  })
  it('turns y around for the file', () => {
    expect(toSvg([square, { points: [[1, 1]], smooth: false }], 20)).toContain('<path d="M0 20 L10 20 L10 10 L0 10 Z"/></g>')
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
})
