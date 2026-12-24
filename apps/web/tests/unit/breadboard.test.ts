import { describe, expect, it } from 'vitest'
import { aboutHole, holeKey, nextStep, sameStrip, stepKey, type BreadboardPlan, type HoleAt } from '@/lib/breadboard'
import { allKeys, keys, type Guide } from '@/lib/guide'
import { applyEvents, initialState } from '@/state/reducer'
import { tabFor } from '@/state/ui'
import type { ForgeEvent } from '@/types/forge'

const hole = (name: string): HoleAt => ({ board: 1, name, beside_row: null, near: null })
const rail = (name: '+ rail' | '- rail', near: number): HoleAt => ({ board: 1, name, beside_row: 'a', near })
const plan: BreadboardPlan = {
  size: 'half', boards: 1, beside: [], warnings: [], notes: [],
  parts: [
    { ref: 'R1', component_id: 'resistor-generic', name: 'Resistor', value: '220 ohm', form: 'resistor', bands: [], legs: [{ pin: '1', pad: '1', hole: hole('f4'), net: 'IN' }, { pin: '2', pad: '2', hole: hole('e4'), net: 'LED' }] },
    { ref: 'D1', component_id: 'led', name: 'LED', value: '', form: 'led', bands: [], legs: [{ pin: 'K', pad: '1', hole: hole('c5'), net: 'GND' }, { pin: 'A', pad: '2', hole: hole('c4'), net: 'LED' }] },
  ],
  wires: [{ net: 'GND', color: 'black', a: { hole: hole('a5'), ref: null, pin: null }, b: { hole: rail('- rail', 4), ref: null, pin: null } }],
  steps: [
    { kind: 'part', title: 'R1', text: ['One leg in f4.'], refs: ['R1'], wire: null, holes: [hole('f4'), hole('e4')] },
    { kind: 'wire', title: 'Black wire', text: ['From a5.'], refs: [], wire: 0, holes: [hole('a5'), rail('- rail', 4)] },
  ],
}

describe('holes', () => {
  it('have names that fit the drawing', () => {
    expect(holeKey(hole('e12'))).toBe('1:e12')
    expect(holeKey({ ...rail('+ rail', 7), board: 2 })).toBe('2:+a7')
  })
  it('are connected in fives, and along the rails', () => {
    const near = sameStrip('1:c4', 'half')
    expect(['1:a4', '1:e4', '1:f4', '1:c5', '2:c4'].map(near)).toEqual([true, true, false, false, false])
    expect(sameStrip('1:+a1', 'half')('1:+a29')).toBe(true)
    expect(sameStrip('1:+a3', 'full')('1:+a61')).toBe(false)
    expect(sameStrip('1:+a3', 'full')('1:-a3')).toBe(false)
  })
  it('tell what is in them and what they are connected with', () => {
    expect(aboutHole(plan, '1:e4')).toMatchObject({ name: 'Hole e4', net: 'LED', here: 'R1, pin 2', others: ['D1, pin A'], strip: 'The holes a4 to e4 are connected.' })
    expect(aboutHole(plan, '1:b5')).toMatchObject({ here: null, net: 'GND', others: ['D1, pin K', 'black wire to the minus rail'] })
    expect(aboutHole(plan, '1:-a9')).toMatchObject({ name: 'The minus rail beside row a', net: 'GND', others: ['black wire to a5'] })
    expect(aboutHole(plan, '1:j20')).toMatchObject({ net: null, others: [], strip: 'The holes f20 to j20 are connected.' })
  })
})

it('goes on at the first step without a tick', () => {
  expect(nextStep(plan, new Set())).toBe(0)
  expect(nextStep(plan, new Set([stepKey(plan.steps[0]!)]))).toBe(1)
  expect(nextStep(plan, new Set(plan.steps.map(stepKey)))).toBe(1)
})

it('counts the steps of the breadboard or the list of wires in the guide, never both', () => {
  const end = (ref: string) => ({ ref, part: 'x', pin: '1', note: '' })
  const wire = { net: 'N', color: 'red', a: end('R1'), b: end('D1') }
  const guide: Guide = { title: '', description: '', final: true, buy: [], print: [], wires: [wire], breadboard: plan, steps: [], code: [], first_test: [], verdicts: [], file: '' }
  expect(allKeys(guide)).toEqual(plan.steps.map(stepKey))
  expect(allKeys(guide, true)).toEqual([keys.wire(wire)])
  expect(allKeys({ ...guide, breadboard: null })).toEqual([keys.wire(wire)])
})

it('is shown when the agent makes one, and not when the user does', () => {
  const event = (actor: 'agent' | 'user') => ({ seq: 4, ts: '2026-01-01T00:00:00Z', project_id: 'p', actor, type: 'breadboard.changed', data: { what: 'made' } }) as ForgeEvent
  expect(tabFor(event('agent'))).toBe('circuit')
  expect(tabFor(event('user'))).toBeNull()
  expect(applyEvents(initialState(), [event('user')]).breadboardChange).toBe(4)
})
