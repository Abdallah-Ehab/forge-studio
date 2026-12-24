import { expect, it } from 'vitest'
import type { Floor } from '@/lib/floor'
import { angleTo, cornersOf, courseOf, doubts, floorWith, floorWithPlaces, into, isIn, nearest, newName, out, paper, resized, trackOf, within, type Box, type Point, type Track } from '@/lib/track'

const mm = (value: number) => ({ value, unit: 'mm' })
const box: Box = { id: 'box1', x: 100, y: 50, width: 200, depth: 100, height: 150, turned: 0 }
const floor: Floor = {
  wheels: [{ joint_id: 'left', diameter: null, grip: 0.9 }], rests: ['ball'], grip: 0.7, slide: 0.1,
  start: { x: { value: 1, unit: 'cm' }, y: mm(0), turned: { value: Math.PI / 2, unit: 'rad' } }, room: null,
  boxes: [{ id: 'box1', x: { value: 10, unit: 'cm' }, y: mm(50), width: mm(200), depth: mm(100), height: mm(150), turned: { value: 0, unit: 'deg' } }],
  walls: [], lines: [{ path: { value: [[0, 0], [10, 0], [10, 10]], unit: 'cm' }, width: mm(20), smooth: true, closed: true }],
}
const empty: Track = { room: null, start: { x: 0, y: 0, turned: 0 }, boxes: [], walls: [], lines: [] }
const car: Point[] = [[-100, -50], [50, -50], [50, 50], [-100, 50]]
const near = (a: Point, b: Point) => { expect(a[0]).toBeCloseTo(b[0], 6); expect(a[1]).toBeCloseTo(b[1], 6) }

it('draws the same smooth line as the simulation', () => {
  const square: Point[] = [[0, 0], [100, 0], [100, 100], [0, 100]]
  expect(courseOf(square, false, false)).toEqual(square)
  expect(courseOf(square, false, true)).toEqual([...square, square[0]])
  const ring = courseOf(square, true, true) // the same numbers as in test_driving.py
  expect(ring).toHaveLength(21)
  near(ring[1]!, [15.2, -8]); near(ring[2]!, [37.6, -12]); near(ring[5]!, [100, 0]); near(ring[20]!, [0, 0])
  const bow = courseOf(square.slice(0, 3), true, false)
  expect(bow).toHaveLength(11)
  near(bow[1]!, [15.2, -1.6]); near(bow[10]!, [100, 100])
})

it('finds the place in a line for a new point', () => {
  const line = { points: [[0, 0], [100, 0], [100, 100]] as Point[], smooth: false, closed: false }
  expect(nearest(line, [50, 3])).toEqual({ far: 3, index: 1 })
  expect(nearest(line, [104, 50])).toEqual({ far: 4, index: 2 })
  expect(nearest(line, [50, 50]).far).toBe(50)
  expect(nearest({ ...line, closed: true }, [50, 50])).toEqual({ far: 0, index: 3 })
})

it('turns and resizes a box around the corner that stays', () => {
  const turned = { ...box, turned: 90 }
  near(out(turned, [100, 0]), [100, 150])
  near(into(turned, [100, 150]), [100, 0])
  expect([isIn(turned, [60, 140]), isIn(turned, [180, 50])]).toEqual([true, false])
  const before = cornersOf(turned)
  const larger = resized(turned, 2, [before[2]![0] - 50, before[2]![1] + 100]) // along its own directions: 100 longer, 50 deeper
  expect([larger.width, larger.depth]).toEqual([300, 150])
  near(cornersOf(larger)[0]!, before[0]!)
  expect(resized(box, 2, [-500, -500])).toMatchObject({ width: 10, depth: 10 }) // never inside out
  expect(angleTo({ x: 0, y: 0, turned: 0 }, [-10, 0.1])).toBe(180)
  expect(angleTo({ x: 0, y: 0, turned: 0 }, [10, 9])).toBe(40)
})

it('keeps what the page doesn’t edit, and what nobody changed', () => {
  const t = trackOf(floor)
  expect(t.start).toEqual({ x: 10, y: 0, turned: 90 })
  expect(t.lines[0]!.points).toEqual([[0, 0], [100, 0], [100, 100]])
  expect(floorWith(floor, t)).toEqual(floor)
  const next = floorWith(floor, { ...t, room: { width: 900, depth: 600 }, lines: [...t.lines, { points: [[1, 1]], width: 20, smooth: false, closed: false }] })
  expect(next).toEqual({ ...floor, room: { width: mm(900), depth: mm(600) } }) // a line of one point is no line
  expect(floorWithPlaces(floor, { box1: [0.3, -0.1234], gone: [1, 1] }).boxes).toEqual([{ ...floor.boxes[0]!, x: mm(300), y: mm(-123.4) }])
  expect(newName({ ...t, walls: [{ id: 'box2', points: [], height: 1 }] }, 'box')).toBe('box3')
})

it('says what will not go well', () => {
  expect(doubts({ ...empty, boxes: [box] }, car)).toEqual(['The machine starts inside box1.'])
  expect(doubts({ ...empty, boxes: [{ ...box, x: 200 }] }, car)).toEqual([])
  expect(doubts({ ...empty, walls: [{ id: 'wall1', points: [[0, -500], [0, 500]], height: 150 }] }, car)).toEqual(['The machine starts on wall1.'])
  const small = { ...empty, room: { width: 190, depth: 400 }, lines: [{ points: [[0, 0], [0, 300]] as Point[], width: 20, smooth: false, closed: false }] }
  expect(doubts(small, car)).toEqual(['The machine doesn’t start inside the room.', 'A line leaves the room.'])
  expect([within(car, [-90, 40]), within(car, [60, 0]), within([], [0, 0])]).toEqual([true, false, false])
  expect(paper(empty, car)).toEqual([795, 530])
})
