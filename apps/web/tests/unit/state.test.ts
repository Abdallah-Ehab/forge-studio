import { expect, it } from 'vitest'
import { FrameStore } from '@/lib/frames'
import { parseQuantity, si } from '@/lib/units'
import { MockServer } from '@/mocks/server'
import { simulateMotion } from '@/mocks/sims'
import { Playback } from '@/state/playback'
import { applyEvents, initialState } from '@/state/reducer'

const log = new MockServer({ until: 'end' }).log

it('gives the same state one event at a time as in one batch', () => {
  const batch = applyEvents(initialState(), log)
  const single = log.reduce((s, e) => applyEvents(s, [e]), initialState())
  expect(single).toEqual(batch)
  expect(applyEvents(batch, log)).toEqual(batch) // a full resend changes nothing
})

it('follows the session: circuit, runs, gates, assembly', () => {
  const s = applyEvents(initialState(), log)
  expect(s.circuit.components.map((c) => c.ref)).toContain('C1')
  expect(s.runs['spice-1']!.run.verdict).toBe('fail')
  expect(s.runs['spice-1']!.circuit.components).toHaveLength(7) // as simulated, before C1
  expect(s.runs['spice-2']!.circuit.components).toHaveLength(8)
  expect(s.runs['motion-1']!.assembly!.instances).toHaveLength(6)
  expect(s.runs['motion-2']!.assembly!.instances).toHaveLength(8)
  expect(Object.keys(s.project!.approved_gates)).toEqual(['G1', 'G2', 'G3', 'G4'])
  expect(s.pending).toBeNull()
  expect(s.feed.every((f) => f.kind !== 'tool' || f.status === 'ok')).toBe(true)
  expect(Object.keys(s.fresh)).toHaveLength(0) // history never animates
})

it('marks only live arrivals as fresh, and removes a component from its nets', () => {
  const s = applyEvents(initialState(), log.slice(0, 40), 1234)
  expect(s.fresh['ref:J1']).toBe(1234)
  const full = applyEvents(initialState(), log)
  const next = { seq: full.lastSeq + 1, ts: '', project_id: 'p', type: 'circuit.component_removed', actor: 'agent', data: { ref: 'R1' } } as const
  const removed = applyEvents(full, [next])
  expect(removed.circuit.nets.some((n) => n.pins.some((p) => p.ref === 'R1'))).toBe(false)
  expect(removed.circuit.nets.find((n) => n.name === 'STATUS')!.pins).toEqual([{ ref: 'U1', pin: 'IO2' }])
})

it('joins streamed message chunks', () => {
  const chunk = (seq: number, text: string, final: boolean) =>
    ({ seq, ts: '', project_id: 'p', type: 'agent.message', actor: 'agent', data: { text, message_id: 'x', final } }) as const
  const s = applyEvents(initialState(), [chunk(1, 'Hel', false), chunk(2, 'lo', true)])
  expect(s.feed).toMatchObject([{ kind: 'agent', text: 'Hello' }])
})

it('decodes frame batches, also out of order, and interpolates', () => {
  const { batches, rows } = simulateMotion('m', 3)
  const store = new FrameStore()
  for (const b of [batches[0]!, ...batches.slice(1).reverse()]) store.append(b)
  const run = store.get('m')!
  const ordered = new FrameStore()
  for (const b of batches) ordered.append(b)
  const good = ordered.get('m')!
  expect(good.count).toBe(rows.length)
  expect(good.value('q(tilt)', 100 * good.dt)).toBeCloseTo(rows[100]!['q(tilt)']!, 5)
  expect(good.value('q(tilt)', 100.5 * good.dt)).toBeCloseTo((rows[100]!['q(tilt)']! + rows[101]!['q(tilt)']!) / 2, 5)
  expect(good.value('nope', 0)).toBeNaN()
  expect(run.count).toBe(rows.length)
  expect(run.value('q(tilt)', 100 * run.dt)).toBeCloseTo(rows[100]!['q(tilt)']!, 5)
})

it('plays 60 recorded frames per second at 1x, with slow motion, looping and stepping', () => {
  const store = new FrameStore()
  for (const b of simulateMotion('m', 3).batches) store.append(b)
  const p = new Playback()
  p.setRun(store.get('m'))
  p.advance(1)
  expect(p.t).toBeCloseTo(1, 6)
  p.setSpeed(0.1)
  p.advance(1)
  expect(p.t).toBeCloseTo(1.1, 6)
  p.seek(5.99)
  p.setSpeed(1)
  p.advance(0.02)
  expect(p.t).toBeCloseTo(0.01, 6)
  p.setLoop(false)
  p.seek(6)
  p.advance(0.1)
  expect([p.t, p.playing]).toEqual([6, false])
  p.stepFrames(-1)
  expect(p.t).toBeCloseTo(6 - 1 / 60, 6)
})

it('formats and parses quantities', () => {
  expect(si(0.0943, 'A')).toBe('94.3 mA')
  expect(si(-1.2, 'V')).toBe('-1.20 V')
  expect(si(0, 'A')).toBe('0 A')
  expect(parseQuantity('0.4 N·m')).toEqual({ value: 0.4, unit: 'N*m' })
  expect(parseQuantity('330Ω')).toEqual({ value: 330, unit: 'ohm' })
  expect(parseQuantity('fast')).toBeNull()
})
