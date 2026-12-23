import { expect, test } from 'vitest'
import { differing, openOffers, sizeText } from '@/lib/variants'
import { applyEvents, initialState } from '@/state/reducer'
import type { ForgeEvent, Part, PartVariant } from '@/types/forge'

const mm = (value: number) => ({ value, unit: 'mm' })
const version = (id: string, thickness: number): PartVariant => ({
  id, title: id, summary: '', pros: [], cons: [], parameters: { length: mm(80), thickness: mm(thickness) }, material: 'pla', mass: { value: 5, unit: 'g' },
  bounding_box: { min: { value: [-40, -30, 0], unit: 'mm' }, max: { value: [40, 30, thickness], unit: 'mm' } }, glb: `${id}.glb`,
})

test('versions are compared by what differs', () => {
  const list = [version('a', 3), version('b', 5)]
  expect(differing(list)).toEqual(['thickness'])
  expect(differing([...list, { ...version('round', 4), parameters: { radius: mm(30) } }])).toEqual(['thickness'])
  expect(sizeText(list[0]!)).toBe('80 × 60 × 3 mm')
})

test('an offer is open until it is decided', () => {
  const offer = { id: 'o', part_id: 'arm', question: '', variants: [version('a', 3), version('b', 5)], recommended_id: null, status: 'open', picked_id: null, comment: null, created_at: '' }
  const event = (seq: number, type: string, data: unknown) => ({ seq, ts: '', project_id: 'p', type, actor: 'agent', data }) as ForgeEvent
  const before = applyEvents(initialState(), [event(1, 'cad.part_created', { id: 'arm' } as Part), event(2, 'variants.changed', offer)])
  expect(openOffers(before).map((o) => o.id)).toEqual(['o'])
  expect(openOffers(applyEvents(before, [event(3, 'variants.changed', { ...offer, status: 'picked', picked_id: 'a' })]))).toEqual([])
})
