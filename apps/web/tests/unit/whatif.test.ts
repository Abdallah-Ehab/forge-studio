import { expect, test } from 'vitest'
import { asValue, choices, essence, range, switchedOff, valueText, type Choice } from '@/lib/whatif'
import type { Control } from '@/lib/bench'
import type { Circuit } from '@/types/forge'

const circuit = {
  components: [{ ref: 'R1', component_id: 'resistor-generic', value: { value: 220, unit: 'ohm' }, params: {}, pins: [], position: { x: 0, y: 0 } }, { ref: 'D1', component_id: 'led', value: null, params: {}, pins: [] }],
  nets: [{ name: 'A', pins: [{ ref: 'R1', pin: '1' }] }],
} as unknown as Circuit
const slider = { id: 'PS1.output_voltage', ref: 'PS1', label: 'Voltage', kind: 'slider', value: 5, minimum: 0, maximum: 12, unit: 'V' } as unknown as Control

test('parts with a value and sliders can be varied', () => {
  const found = choices(circuit, [slider, { ...slider, id: 'U2.temperature', reading: true }], (ref) => circuit.components.find((c) => c.ref === ref)?.value)
  expect(found.map((c) => [c.id, c.low, c.high])).toEqual([['R1', '55 Ω', '880 Ω'], ['PS1.output_voltage', '0', '12']])
  expect(range(found[0]!, '100', '4.7k')).toEqual({ low: 100, high: 4700, unit: 'ohm' })
  expect(range(found[0]!, '55 Ω', '880 Ω')).toEqual({ low: 55, high: 880, unit: 'ohm' })
  expect(range(found[0]!, '1k', '100')).toMatch('smaller')
  expect(range(found[0]!, 'a lot', '100')).toMatch('220 and 4.7k')
  expect(range(found[1]!, '1', '5 V')).toEqual({ low: 1, high: 5, unit: 'V' })
  expect(range(found[1]!, '1', '99')).toBe('It goes from 0 to 12 V.')
  expect(range(found[1]!, '', '5')).toBe('Write two numbers.')
})

test('capacitors keep their size', () => {
  const c: Choice = { id: 'C1', kind: 'capacitor', unit: 'uF', label: '', low: '', high: '' }
  expect(range(c, '100n', '10 µF')).toEqual({ low: 1e-7, high: 1e-5, unit: 'F' })
  expect(asValue(4.7e-6, 'F')).toEqual({ value: 4.7, unit: 'uF' })
  expect(asValue(0.0022, 'F')).toEqual({ value: 2200, unit: 'uF' })
  expect(asValue(4700, 'ohm')).toEqual({ value: 4.7, unit: 'kohm' })
  expect(valueText(1e-7, 'F')).toBe('100 nF')
  expect(valueText(0.5, '')).toBe('0.500')
})

test('moving a part or changing the varied value keeps a result', () => {
  const [r1, d1] = circuit.components
  const moved = { ...circuit, components: [{ ...r1!, position: { x: 9, y: 9 } }, d1!] } as Circuit
  const other = { ...circuit, components: [{ ...r1!, value: { value: 1, unit: 'kohm' } }, d1!] } as Circuit
  expect(essence(moved, [])).toBe(essence(circuit, []))
  expect(essence(other, [])).not.toBe(essence(circuit, []))
  expect(essence(other, [], 'R1')).toBe(essence(circuit, [], 'R1'))
})

test('a suggested range is accepted, also when its ends are not round', () => {
  for (const [minimum, maximum] of [[0, 13.5], [5.62277, 84.3415], [11.1111, 166.6667]]) {
    const [c] = choices({ ...circuit, components: [] }, [{ ...slider, minimum: minimum!, maximum: maximum! }], () => null)
    expect(range(c!, c!.low, c!.high)).toEqual({ low: minimum, high: maximum, unit: 'V' })
  }
})

test('a switched pin makes a result old, and what is off is told', () => {
  const pin = (level: string) => ({ id: 'U1.D9', ref: 'U1', label: '', kind: 'pin', value: { level }, reading: false }) as unknown as Control
  const button = { id: 'SW1.active', ref: 'SW1', label: '', kind: 'button', value: false, names: null, reading: false } as unknown as Control
  expect(essence(circuit, [pin('off')])).not.toBe(essence(circuit, [pin('high')]))
  expect(switchedOff([pin('off'), button])).toEqual(['U1.D9 is off', 'SW1 is not pressed'])
  expect(switchedOff([pin('high'), { ...button, value: true }])).toEqual([])
})
