import { Group, Mesh, Plane, Vector3, type Intersection } from 'three'
import { expect, it } from 'vitest'
import { firstVisible, fromSpot, toPart } from '@/lib/spot'
import { applyEvents, initialState } from '@/state/reducer'
import type { ForgeEvent, Spot } from '@/types/forge'

it('turns a click into Forge’s own coordinates and back', () => {
  const at = new Vector3(0.01, 0.03, -0.02)
  const point = toPart(at)
  expect(point.unit).toBe('mm')
  ;[10, 20, 30].forEach((v, i) => expect(point.value[i]).toBeCloseTo(v))
  const back = fromSpot({ part_id: 'lid', instance_id: null, point } as Spot)
  expect(back.point.distanceTo(at)).toBeLessThan(1e-9)
})

it('clicks through what is cut away', () => {
  const placed = (id: string) => { const g = new Group(); g.userData.instance_id = id; const m = new Mesh(); g.add(m); return m }
  const hit = (id: string, x: number) => ({ object: placed(id), point: new Vector3(x, 0, 0), distance: 0 }) as unknown as Intersection
  const hits = [hit('front', 2), hit('behind', 0)]
  expect(firstVisible(hits, null)?.instanceId).toBe('front')
  expect(firstVisible(hits, new Plane(new Vector3(-1, 0, 0), 1))?.instanceId).toBe('behind') // keeps x below 1
  expect(firstVisible(hits, new Plane(new Vector3(-1, 0, 0), -5))).toBeNull()
})

it('reads messages from before places could be marked', () => {
  const old = { seq: 1, ts: '2026-01-01T00:00:00Z', project_id: 'p', actor: 'user', type: 'user.message', data: { text: 'hi' } } as unknown as ForgeEvent
  expect(applyEvents(initialState(), [old]).feed[0]).toMatchObject({ kind: 'user', text: 'hi', spot: null })
})
