import { Box3, Vector3 } from 'three'
import { expect, test } from 'vitest'
import { toBase } from '@/lib/units'
import { encodeFrames, RunFrames } from '@/lib/frames'
import { firstPlace, freeId, placeAt, withThings, type Thing } from '@/lib/things'

const mm = (value: number) => ({ value, unit: 'mm' })
const block: Thing = { id: 'block1', shape: 'box', width: mm(20), depth: mm(40), height: mm(60), mass: { value: 10, unit: 'g' }, x: mm(100), y: mm(50), above: mm(0), turned: { value: 90, unit: 'deg' }, grip: 0.5 }

test('a thing stands on the table, turned from x towards y', () => {
  const m = firstPlace(block, 0.01)
  expect(new Vector3().applyMatrix4(m).toArray()).toEqual([0.1, expect.closeTo(0.04), -0.05])
  const front = new Vector3(0.01, 0, 0).applyMatrix4(m)
  expect(front.z).toBeCloseTo(-0.06) // y in Forge is -z in the scene
})

test('a run moves and turns it as the first place does', () => {
  const run = new RunFrames('r', 'cosim', ['x', 'y', 'z', 'qw', 'qx', 'qy', 'qz'].map((c) => `thing:block1(${c})`), 0, 0.01)
  expect(placeAt(run, 'block1', 0)).toBeNull()
  const half = Math.SQRT1_2
  run.append({ run_id: 'r', kind: 'cosim', t0: 0, dt: 0.01, channels: run.channels, frames: encodeFrames(new Float32Array([0.1, 0.05, 0.04, half, 0, 0, half])) } as never)
  const [a, b] = [placeAt(run, 'block1', 0)!, firstPlace(block, 0.01)]
  a.elements.forEach((v, n) => expect(v).toBeCloseTo(b.elements[n]!, 5))
  expect(placeAt(run, 'other', 0)).toBeNull()
})

test('the camera sees everything, and names are free', () => {
  const all = withThings(new Box3(new Vector3(0, 0, 0), new Vector3(0.05, 0.05, 0.05)), [block], 0)
  expect(all.max.x).toBeCloseTo(0.12)
  expect(all.max.y).toBeCloseTo(0.06)
  expect(freeId('box', [block])).toBe('block2')
  expect(freeId('can', [block])).toBe('can1')
})

test('a weight in grams is a mass in kg', () => {
  expect(toBase(block.mass)).toBeCloseTo(0.01)
})
