import { expect, test } from 'vitest'
import { encodeFrames, RunFrames } from '@/lib/frames'
import { toCsv } from '@/lib/save'

test('a recording becomes a table', () => {
  const run = new RunFrames('r', 'spice_tran', ['V(A,B)', 'I(R1)', 'q(arm)'], 0, 0.1)
  run.append({ run_id: 'r', kind: 'spice_tran', t0: 0, dt: 0.1, channels: run.channels, frames: encodeFrames(Float32Array.from([5, 0.02, 1, 4.9, -1e-9, 2])) })
  expect(toCsv(run)).toBe('Time in s,"V(A,B) in V",I(R1) in A,q(arm)\n0,5,0.02,1\n0.1,4.9,-1e-9,2\n')
})
