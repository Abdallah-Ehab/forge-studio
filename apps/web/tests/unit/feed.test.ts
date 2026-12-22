import { expect, it } from 'vitest'
import { applyEvents, initialState } from '@/state/reducer'
import type { ForgeEvent } from '@/types/forge'

const event = (seq: number, type: string, data: object) => ({ seq, ts: '2026-01-01T00:00:00Z', project_id: 'p', actor: 'agent', type, data }) as unknown as ForgeEvent
const call = (seq: number, id: string) => event(seq, 'agent.tool_call', { call_id: id, name: 'requirements_set', title: 'Set requirements', args: {} })
const result = (seq: number, id: string) => event(seq, 'agent.tool_result', { call_id: id, name: 'requirements_set', ok: true, duration_s: 0.1, result: null, truncated: false })
const stage = (seq: number) => event(seq, 'workflow.stage_changed', { from_stage: 'INTAKE', to_stage: 'REQUIREMENTS', reason: '', stale_stages: [] })
const kinds = (events: ForgeEvent[]) => applyEvents(initialState(), events).feed.map((f) => (f.kind === 'tool' ? `${f.kind} ${f.status}` : f.kind))

it('puts the call that opens a stage under the stage heading', () => {
  expect(kinds([call(1, 'a'), stage(2), result(3, 'a')])).toEqual(['stage', 'tool ok'])
})
it('does so for a simulation too, whose card is already below the call', () => {
  const started = event(2, 'sim.started', { run_id: 'r', kind: 'spice_tran', title: 'Start-up' })
  expect(kinds([call(1, 'a'), started, stage(3), result(4, 'a')])).toEqual(['stage', 'tool ok', 'sim'])
})
it('leaves a call that has already finished above the heading', () => {
  expect(kinds([call(1, 'a'), result(2, 'a'), stage(3)])).toEqual(['tool ok', 'stage'])
})
