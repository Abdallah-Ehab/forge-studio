import { expect, it } from 'vitest'
import { oneAtATime, profileId, totalWeight, type PartPrint } from '@/lib/print'
import { applyEvents, initialState } from '@/state/reducer'
import { tabFor } from '@/state/ui'
import type { ForgeEvent, Question } from '@/types/forge'

const part = (grams: number | null, quantity: number) => ({ weight: grams === null ? null : { value: grams, unit: 'g' }, quantity }) as PartPrint
const event = (seq: number, type: string, data: unknown, actor = 'agent') => ({ seq, ts: '', project_id: 'p', type, actor, data }) as ForgeEvent

it('adds up weights only when all of them are known', () => {
  expect(totalWeight([part(10, 2), part(5, 0)])).toBe(25)
  expect(totalWeight([part(10, 2), part(null, 1)])).toBeNull()
})

it('makes a safe id that is not taken', () => {
  expect(profileId(' Ender 3 (garage) ', [])).toBe('ender-3-garage')
  expect(profileId('PLA', ['pla', 'pla-2'])).toBe('pla-3')
  expect(profileId('طابعة', [])).toBe('mine')
})

it('never runs a job twice at once, and runs it again after a late request', async () => {
  let running = 0, most = 0, runs = 0
  const go = oneAtATime(async () => { runs++; most = Math.max(most, ++running); await new Promise((r) => setTimeout(r, 5)); running-- })
  go(); go(); go()
  await new Promise((r) => setTimeout(r, 40))
  expect([runs, most]).toEqual([2, 1])
  go()
  await new Promise((r) => setTimeout(r, 20))
  expect(runs).toBe(3)
})

it('keeps questions and their answers, apart from approvals', () => {
  const q: Question = {
    id: 'q', text: 'Which?', context: '', options: [{ id: 'a', title: 'A', summary: '', pros: [], cons: [] }, { id: 'b', title: 'B', summary: '', pros: [], cons: [] }],
    recommended_option_id: null, recommendation: '', status: 'open', answer: null, created_at: '',
  }
  const asked = applyEvents(initialState(), [event(1, 'question.asked', q)], 5)
  expect([asked.questions.q!.status, asked.fresh['ask:q'], asked.pending]).toEqual(['open', 5, null])
  const done = applyEvents(asked, [event(2, 'question.answered', { ...q, status: 'answered', answer: { option_id: 'b', text: null, ts: '', actor: 'user' } }, 'user')])
  expect(done.questions.q!.answer!.option_id).toBe('b')
  expect(done.feed.map((f) => f.kind)).toEqual(['question', 'answer'])
  expect(asked.questions.q!.status).toBe('open') // the earlier state is unchanged, for replay
})

it('opens the print page only for the agent’s changes', () => {
  const plan = { printer: null, material: null, chosen_by: null, parts: {} }
  expect(tabFor(event(1, 'print.changed', plan))).toBe('print')
  expect(tabFor(event(1, 'print.changed', plan, 'user'))).toBeNull()
  expect(applyEvents(initialState(), [event(7, 'print.changed', plan)]).printChange).toBe(7)
})
