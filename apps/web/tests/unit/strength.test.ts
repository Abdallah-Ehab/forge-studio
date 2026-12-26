import { Vector3 } from 'three'
import { expect, it } from 'vitest'
import { colorOf, exaggeration, newtons, readResult, strengthGeometry, testInput, type Pushed } from '@/lib/strength'

const at = { partId: 'arm', instanceId: 'arm', point: new Vector3(0.01, 0.02, 0.03) }
const push = (patch: Partial<Pushed> = {}): Pushed => ({ at, around: false, amount: '10', unit: 'N', way: 'into', ...patch })
const pack = (a: Float32Array | Uint32Array) => btoa(String.fromCharCode(...new Uint8Array(a.buffer)))
const file = (most_moved: number) => new TextEncoder().encode(JSON.stringify({
  part_id: 'arm', points: pack(new Float32Array([0, 0, 0, 100, 0, 0, 0, 100, 0])), triangles: pack(new Uint32Array([0, 1, 2])),
  moved: pack(new Float32Array([0, 0, 0, 0, 0, -1, 0, 0, 0])), used: pack(new Float32Array([0, 1, 0.5])), safety: 2, holds: 1, most_moved, weakest: [0, 0, 0],
  force: 10, layers: true, layers_part_first: false, advice: [],
})).buffer

it('reads the load as people type it', () => {
  expect(newtons({ amount: '2,5', unit: 'N' })).toBe(2.5)
  expect(newtons({ amount: ' 1 ', unit: 'kg' })).toBeCloseTo(9.807, 3)
  for (const amount of ['', '0', '-3', 'much']) expect(newtons({ amount, unit: 'N' })).toBeNull()
})
it('makes the input of the tool only when it is complete', () => {
  expect(testInput('arm', [], [push()], 2)).toBeNull()
  expect(testInput('arm', [{ at, around: false }], [push({ amount: '' })], 2)).toBeNull()
  const input = testInput('arm', [{ at, around: true }], [push(), push({ way: 'down' })], 3)!
  expect(input.held[0]).toMatchObject({ around: { value: 8, unit: 'mm' } })
  expect(input.pushes[0]).not.toHaveProperty('direction')
  expect(input.pushes[1]).toMatchObject({ direction: [0, 0, -1], force: { value: 10, unit: 'N' } })
  input.pushes[0]!.point.value.forEach((v, i) => expect(v).toBeCloseTo([10, -30, 20][i]!))
})
it('lets one thing fall, and only one', () => {
  const held = [{ at, around: false }]
  expect(testInput('arm', held, [push({ falls: '12,5' })], 2)!.pushes[0]).toMatchObject({ falls_from: { value: 12.5, unit: 'cm' } })
  for (const falls of ['', '-1', 'high', '2000']) expect(testInput('arm', held, [push({ falls })], 2)).toBeNull()
  expect(testInput('arm', held, [push({ falls: '10' }), push()], 2)!.pushes[0]).not.toHaveProperty('falls_from')
})
it('turns the result into a surface with y up', () => {
  const r = readResult(file(1))
  const { rest, move } = strengthGeometry(r)
  expect(rest[8]).toBeCloseTo(-0.1) // 100 mm to the back
  expect(move[4]).toBeCloseTo(-0.001) // 1 mm down
  expect(exaggeration(r)).toBe(10)
  expect(exaggeration(readResult(file(50)))).toBe(1)
})
it('is red where the material gives way and yellow at the limit', () => {
  expect(colorOf(1, 2).getHexString()).toBe('ff3b2e')
  expect(colorOf(7, 2).getHexString()).toBe('ff3b2e')
  expect(colorOf(0.5, 2).getHexString()).toBe('f0cf56')
})
