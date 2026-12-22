import { expect, it } from 'vitest'
import { applyEvents, initialState } from '@/state/reducer'
import { MockServer } from '@/mocks/server'
import type { ForgeEvent } from '@/types/forge'

const overlap = { a: 'yoke', b: 'camera', volume: { value: 12, unit: 'mm^3' }, center: { value: [0, 0, 0], unit: 'mm' }, joint_positions: { tilt: { value: 45, unit: 'deg' } } }
const result = (seq: number, data: object) => ({
  seq, ts: '', project_id: 'p', type: 'agent.tool_result', actor: 'agent',
  data: { call_id: 'c', name: 'assembly_check_interference', title: '', ok: true, duration_s: 1, error: null, truncated: false, result: null, ...data },
}) as unknown as ForgeEvent

it('reads overlaps from the tool’s result, and never keeps old ones', () => {
  const found = applyEvents(initialState(), [result(1, { result: { report: { ok: false, interferences: [overlap] }, design_hash: 'x' } })])
  expect(found.interference).toEqual([overlap])
  const tooLong = applyEvents(found, [result(2, { truncated: true })])
  expect(tooLong).toMatchObject({ interference: [], interferenceMissing: true })
  const clear = applyEvents(tooLong, [result(3, { result: { report: { ok: true, interferences: [] } } })])
  expect(clear).toMatchObject({ interference: [], interferenceMissing: false })
})

it('withdraws a waiting proposal when an earlier gate is reopened', () => {
  const waiting = applyEvents(initialState(), new MockServer({ until: 'G3' }).log)
  expect(waiting.pending?.gate).toBe('G3')
  const s = applyEvents(waiting, [{
    seq: waiting.lastSeq + 1, ts: '', project_id: 'p', type: 'gate.decided', actor: 'user',
    data: { id: 'd', gate: 'G1', decision: 'reopen', proposal_id: null, option_id: null, feedback: null, ts: '', kind: null, actor: 'user', signature: '' },
  }])
  expect(s.pending).toBeNull()
  expect(s.proposals['prop-mech']!.status).toBe('superseded')
  expect(s.project!.approved_gates).toEqual({})
})
