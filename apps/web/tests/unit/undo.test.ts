import { beforeEach, expect, test, vi } from 'vitest'
import { drillAgain, forget, putBack, remember, undo, useUndo } from '@/state/undo'
import type { Assembly, Part } from '@/types/forge'

beforeEach(() => { useUndo.setState({ steps: [], busy: false, error: null }); vi.useRealTimers() })

const mm = (...v: number[]) => ({ value: v, unit: 'mm' })
const move = (id: string, x: number): [string, object] => ['assembly_move_part', { instance_id: id, transform: { translation: mm(x, 0, 0) } }]

test('quick key presses are one step, and lead back to the beginning', async () => {
  vi.useFakeTimers()
  remember('Move A', [move('a', 0)])
  vi.advanceTimersByTime(300)
  remember('Move A', [move('a', 1)])
  remember('Move B', [move('b', 5)])
  vi.advanceTimersByTime(5000)
  remember('Move B', [move('b', 6)])
  expect(useUndo.getState().steps.map((s) => s.calls[0])).toEqual([move('a', 0), move('b', 5), move('b', 6)])
  const called: unknown[] = []
  await undo(async (tool, args) => { called.push([tool, args]) })
  expect(called).toEqual([move('b', 6)])
  expect(useUndo.getState().steps).toHaveLength(2)
})

test('a step that fails says why and doesn’t block the older ones', async () => {
  remember('Add A', [['assembly_remove', { kind: 'instance', id: 'a' }]])
  remember('Drill', [['cad_fill_hole', { part_id: 'a', hole_id: 'x' }]])
  await undo(() => Promise.reject(new Error('no')))
  expect(useUndo.getState().error).toBeTruthy()
  expect(useUndo.getState().steps.map((s) => s.label)).toEqual(['Add A'])
  forget()
  expect(useUndo.getState().steps).toHaveLength(0)
})

test('a removed part comes back with its joints, and coupled joints come last', () => {
  const place = { translation: mm(0, 0, 0), rotation: [1, 0, 0, 0] }
  const instances = ['base', 'arm', 'gear'].map((id) => ({ id, part_id: id, transform: place }))
  const joints = [{ id: 'mesh', kind: 'gear', parent: 'arm', child: 'gear', driver_joint_id: 'turn', driven_joint_id: 'spin' }, { id: 'turn', kind: 'revolute', parent: 'base', child: 'arm' }, { id: 'spin', kind: 'revolute', parent: 'base', child: 'gear' }]
  const assembly = { name: 'x', instances, joints, actuators: [{ id: 'm', joint_id: 'turn' }, { id: 'n', joint_id: 'spin' }], loads: [{ id: 'l', instance_id: 'arm' }] } as unknown as Assembly
  const calls = putBack(assembly, assembly.instances[1]!)
  expect(calls.map(([tool, a]) => `${tool} ${(a as { id: string }).id}`)).toEqual(['assembly_add_part arm', 'assembly_add_joint turn', 'assembly_add_joint mesh', 'assembly_set_actuator m', 'assembly_set_load l'])
})

test('a filled hole is drilled again where it was', () => {
  const part = { id: 'p', holes: [{ fastening: 'by-hand-1', diameter: { value: 4, unit: 'mm' }, start: mm(1, 2, 6.5), end: mm(1, 2, -0.5) }] } as unknown as Part
  expect(drillAgain(part, 'by-hand-1')).toEqual(['cad_drill_hole', { part_id: 'p', point: mm(1, 2, 6), diameter: { value: 4, unit: 'mm' }, depth: { value: 6.5, unit: 'mm' } }])
  expect(drillAgain(part, 'other')).toBeNull()
})
