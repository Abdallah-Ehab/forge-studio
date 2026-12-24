import { BoxGeometry, Group, Mesh, OrthographicCamera, Plane, Raycaster, Vector2, Vector3, type Intersection } from 'three'
import { expect, it } from 'vitest'
import { apart, cornerNear, firstVisible, fromSpot, toPart } from '@/lib/spot'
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

it('takes the corner next to a click, but only next to it', () => {
  const camera = new OrthographicCamera(-1, 1, 1, -1, 0, 10) // 200 px for 2 units
  camera.position.z = 5
  camera.updateMatrixWorld()
  const box = new Mesh(new BoxGeometry(1, 1, 1))
  box.position.x = 0.1
  box.updateMatrixWorld()
  const at = (x: number, y: number) => { const r = new Raycaster(); r.setFromCamera(new Vector2(x, y), camera); return r.intersectObject(box)[0]! }
  const size = { width: 200, height: 200 }
  expect(cornerNear(at(0.55, 0.46), camera, size, null)?.toArray().map((v) => Math.round(v * 1000) / 1000)).toEqual([0.6, 0.5, 0.5])
  expect(cornerNear(at(0.4, 0.3), camera, size, null)).toBeNull()
  expect(cornerNear(at(0.55, 0.46), camera, size, new Plane(new Vector3(-1, 0, 0), 0.58))).toBeNull() // that corner is cut away
})

it('says how far two places are apart, with z up', () => {
  const d = apart(new Vector3(0, 0, 0), new Vector3(0.03, 0.12, -0.04))
  expect(d.far).toBeCloseTo(130)
  ;[30, 40, 120].forEach((v, i) => expect(d.along[i]).toBeCloseTo(v))
})
