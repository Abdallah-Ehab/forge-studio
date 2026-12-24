import { expect, test } from 'vitest'
import { progress, snap, turned, withMoved, type Board } from '@/lib/board'
import { applyEvents, initialState } from '@/state/reducer'
import { tabFor } from '@/state/ui'
import type { ForgeEvent } from '@/types/forge'

const pad = (net: string, x: number) => ({ number: '1', pin: '1', net, x, y: 0, w: 1, h: 1, round: true, drill: 0.8 })
const part = (ref: string, x: number, nets: string[]) => ({
  ref, name: ref, value: '', footprint: 'f', footprint_name: 'F', choices: ['f'], x, y: 5, rotation: 0 as const, fixed: false, for_wires: false, notes: [], sources: [],
  shape: { pads: nets.map((n, i) => pad(n, i)), lines: [], dot: null, room: [], labels: [], name_at: [0, 0] as [number, number] },
})
const mm = (value: number) => ({ value, unit: 'mm' })
const board: Board = {
  exists: true, from_draft: false, stale: false, changes: [], width: mm(40), height: mm(30), rules: 'board_maker', parts: [part('R1', 5, ['A', 'B']), part('R2', 15, ['B', 'C'])],
  without_footprint: [], left_out: {}, holes: [], nets: [], ground_pour: true, routed: true, connections: 2, via_count: 1, problems: [], checks: null, not_checked: [],
  missing: [{ net: 'B', a: { ref: 'R1', pin: '2', pad: 1, x: 6, y: 5 }, b: { ref: 'R2', pin: '1', pad: 0, x: 15, y: 5 } }],
  tracks: [{ net: 'A', layer: 'top', width: 0.3, points: [[0, 0], [5, 5]] }, { net: 'C', layer: 'bottom', width: 0.3, points: [[16, 5], [20, 5]] }],
  vias: [{ net: 'A', x: 1, y: 1, diameter: 0.7, drill: 0.3 }],
}

test('a part that is dragged takes its threads along and drops its tracks', () => {
  const moved = withMoved(board, 'R1', 7, 9)
  expect(moved.parts[0]).toMatchObject({ x: 7, y: 9 })
  expect(moved.missing[0]!.a).toMatchObject({ x: 8, y: 9 })
  expect(moved.missing[0]!.b).toMatchObject({ x: 15, y: 5 })
  expect(moved.tracks!.map((t) => t.net)).toEqual(['C'])
  expect(moved.vias).toEqual([])
  expect(board.tracks).toHaveLength(2)
  expect(withMoved(board, 'R1', 5, 5)).toBe(board)
  expect(withMoved(board, 'R9', 1, 1)).toBe(board)
})

test('turning is anticlockwise, like on the server', () => {
  expect(turned([1, 0], 90).map((v) => v + 0)).toEqual([0, -1])
  expect(turned([0, 1], 90).map((v) => v + 0)).toEqual([1, 0])
  expect(turned([1, 2], 180).map((v) => v + 0)).toEqual([-1, -2])
})

test('places snap to the grid of the router', () => {
  expect(snap(1.3)).toBe(1.27)
  expect(snap(-0.2)).toBe(0)
})

test('the state of the tracks in words', () => {
  expect(progress(board)).toBe('1 of 2 connections have no track.')
  expect(progress({ ...board, missing: [] })).toBe('All 2 connections have a track.')
  expect(progress({ ...board, tracks: [] })).toBe('No tracks yet. 2 connections to make.')
})

test('only the agent’s changes to the board bring the circuit tab up', () => {
  const event = (actor: 'agent' | 'user') => ({ seq: 4, ts: '2026-01-01T00:00:00Z', project_id: 'p', actor, type: 'board.changed', data: { what: 'routed' } }) as ForgeEvent
  expect(tabFor(event('agent'))).toBe('circuit')
  expect(tabFor(event('user'))).toBeNull()
  expect(applyEvents(initialState(), [event('user')]).boardChange).toBe(4)
})
