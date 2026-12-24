import { expect, test } from 'vitest'
import { cutAt, freeSpot, grow, parseValue, wireTarget, withPending, addChange, firstOf, type Bench, type Change, type ControlValue } from '@/lib/bench'
import { Playback } from '@/state/playback'
import { RunFrames } from '@/lib/frames'
import { layoutCircuit, symbolKind } from '@/lib/graph'
import type { Circuit } from '@/types/forge'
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
  p.loop = false
  p.tail = 1
  p.seek(0.9); p.advance(0.3)
  expect(p.t).toBe(1)
  expect(p.playing).toBe(true)
  p.tail = 0.5
  p.seek(0.9); p.advance(0.3)
  expect(p.t).toBeCloseTo(0.7)
})

test('play starts again when a run stands at its end, and pause only pauses', () => {
  const p = new Playback()
  p.setRun({ duration: 1, dt: 1 / 60, runId: 'x' } as unknown as RunFrames)
  p.loop = false
  p.tail = 1
  p.seek(1)
  expect([p.playing, p.ended]).toEqual([true, true])
  p.toggle()
  expect([p.t, p.playing, p.ended]).toEqual([0, true, false])
  p.toggle()
  expect(p.playing).toBe(false)
  p.seek(1); p.pause()
  expect(p.t).toBe(1)
})

test('live time waits for samples', () => {
  const p = new Playback()
  p.setRun({ duration: 1, dt: 1 / 200, runId: 'x' } as unknown as RunFrames)
  p.live = 1
  p.advance(0.4)
  expect(p.t).toBeCloseTo(0.4)
  p.advance(2)
  expect([p.t, p.playing]).toEqual([1, true])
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

const twoParts = layoutCircuit({
  name: 'x', rails: [], subcircuits: [],
  components: ['R1', 'R2', 'R3'].map((ref, i) => ({
    ref, component_id: 'resistor-generic', category: 'passive', value: null, params: {}, position: { x: i * 10, y: 0, rotation: 0, mirrored: false },
    pins: [{ id: '1', name: '1', kind: 'passive' }, { id: '2', name: '2', kind: 'passive' }],
  })),
  nets: [{ name: 'A', kind: 'signal', route: [], pins: [{ ref: 'R1', pin: '2' }, { ref: 'R2', pin: '1' }] }],
} as unknown as Circuit)

test('a wire end finds a pin first, then a wire, then nothing', () => {
  const pin = twoParts.byRef.get('R3')!.pins[0]!
  expect(wireTarget(twoParts, { x: pin.x + 6, y: pin.y - 5 }, 'R1.1')?.pin).toBe('R3.1')
  const [a, b] = [twoParts.byRef.get('R1')!.pins[1]!, twoParts.byRef.get('R2')!.pins[0]!]
  expect(wireTarget(twoParts, { x: (a.x + b.x) / 2, y: a.y + 4 }, 'R3.1')?.pin).toMatch(/^R[12]\.[12]$/)
  expect(wireTarget(twoParts, { x: a.x, y: a.y + 90 }, 'R3.1')).toBeNull()
})

test('cutting a piece names the pins on one side', () => {
  const route = twoParts.routes[0]!
  expect(cutAt(route, route.pieces[0]!)).toEqual({ op: 'cut', net: 'A', pins: ['R2.1'] })
})

test('a new part gets a place of its own', () => {
  const at = freeSpot(twoParts, { x: 0, y: 0 })
  for (const p of twoParts.placed) expect(Math.abs(p.x - at.x) > 60 || Math.abs(p.y - at.y) > 40).toBe(true)
})

test('values are read the way people write them', () => {
  expect(parseValue('4.7k', 'resistor')).toEqual({ value: 4.7, unit: 'kohm' })
  expect(parseValue('220 Ω', 'resistor')).toEqual({ value: 220, unit: 'ohm' })
  expect(parseValue('1 Mohm', 'resistor')).toEqual({ value: 1, unit: 'Mohm' })
  expect(parseValue('10 µF', 'capacitor')).toEqual({ value: 10, unit: 'uF' })
  expect(parseValue('100n', 'capacitor')).toEqual({ value: 100, unit: 'nF' })
  expect(parseValue('0,5 mH', 'inductor')).toEqual({ value: 0.5, unit: 'mH' })
  for (const bad of ['', 'abc', '0', '-5', '10 V', '10 uF']) expect(parseValue(bad, 'resistor')).toBeNull()
})

test('keeps a press and its release, but only the last place of a slider', () => {
  let waiting: Change[] = []
  const add = (control: string, value: ControlValue) => { waiting = addChange(waiting, control, value) }
  add('SW1.active', true); add('R1.position', 0.2); add('SW1.active', false); add('R1.position', 0.7)
  expect(waiting).toEqual([{ control: 'SW1.active', value: true }, { control: 'R1.position', value: 0.7 }, { control: 'SW1.active', value: false }])
  // A tap of a key moves a stick there and back. Both count, one at a time.
  waiting = addChange(addChange([], 'U1.x', 1, true), 'U1.x', 0.5, true)
  expect(firstOf([{ control: 'SW1.active', value: true }, ...waiting, { control: 'SW1.active', value: false }])).toEqual({
    now: [{ control: 'SW1.active', value: true }, waiting[0], { control: 'SW1.active', value: false }], later: [waiting[1]],
  })
})
