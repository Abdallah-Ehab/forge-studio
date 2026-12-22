import { expect, test } from 'vitest'
import { grow, withPending, type Bench } from '@/lib/bench'
import { Playback } from '@/state/playback'
import { RunFrames } from '@/lib/frames'
import { symbolKind } from '@/lib/graph'
import { zoomed } from '@/components/Scope'

const bench = {
  circuit: { components: [{ ref: 'SW1', params: {} }, { ref: 'R1', params: {} }], nets: [], rails: [] },
  controls: [{ id: 'SW1.active', ref: 'SW1', kind: 'switch', value: false }, { id: 'PS1.output_voltage', ref: 'PS1', kind: 'slider', value: 5 }],
} as unknown as Bench

test('a change shows before the server answers', () => {
  expect(withPending(bench, new Map())).toBe(bench)
  const next = withPending(bench, new Map<string, boolean | number>([['SW1.active', true], ['PS1.output_voltage', 9]]))
  expect(next.controls.map((c) => c.value)).toEqual([true, 9])
  expect(next.circuit.components.map((c) => c.params)).toEqual([{ active: true }, {}])
  expect(bench.circuit.components[0]!.params).toEqual({})
})

test('scales only grow', () => {
  const level = (channel: string, value: number) => ({ channel, final: { value, unit: '' }, peak: { value, unit: '' } })
  const big = grow(null, [level('V(A)', 12), level('I(R1)', -0.5)], 6)
  expect(big).toEqual({ volts: [0, 12], amps: 0.5, watts: 6 })
  expect(grow(big, [level('V(A)', 5), level('I(R1)', 0.1)], 1)).toEqual(big)
})

test('playback stays at the end, or repeats the settled part', () => {
  const p = new Playback()
  p.setRun({ duration: 1, dt: 1 / 60, runId: 'x' } as unknown as RunFrames)
  p.tail = 1
  p.seek(0.9); p.advance(0.3)
  expect(p.t).toBe(1)
  expect(p.playing).toBe(true)
  p.tail = 0.5
  p.seek(0.9); p.advance(0.3)
  expect(p.t).toBeCloseTo(0.7)
})

test('the library LED is drawn as an LED', () => {
  const part = { component_id: 'kingbright-wp7113id', category: 'semiconductor', pins: [{ id: 'A' }, { id: 'K' }] }
  expect(symbolKind(part as unknown as Parameters<typeof symbolKind>[0])).toBe('led')
})

test('zooming keeps the point under the mouse and stays inside the run', () => {
  expect(zoomed(null, 5, 0.5, 10, 0.01)).toEqual([2.5, 7.5])
  expect(zoomed([2.5, 7.5], 2.5, 0.5, 10, 0.01)).toEqual([2.5, 5])
  expect(zoomed([0, 5], 1, 4, 10, 0.01)).toBeNull()
  const [a, b] = zoomed([0, 0.1], 0, 1e-6, 10, 0.01)!
  expect(a).toBe(0)
  expect(b).toBeCloseTo(0.08)
})
