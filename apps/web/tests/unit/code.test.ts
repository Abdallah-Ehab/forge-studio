import { beforeEach, expect, test, vi } from 'vitest'
import { ApiError } from '@/lib/api'
import { CodeFile, type BoardCode } from '@/lib/code'

const board = (code: string | null): BoardCode => ({
  ref: 'U1', name: 'Uno', ide_name: null, in_circuit: true, can_check: true, pins: [], bus_parts: [], path: 'firmware/U1/U1.ino', code, revision: code && `r:${code}`, starter: 'start',
})
let disk: string | null
let fail: Error | null
const api = {
  callTool: async (_: string, name: string, args: unknown): Promise<unknown> => {
    await Promise.resolve()
    if (name === 'firmware_get') return { boards: [board(disk)] }
    if (fail) throw fail
    const a = args as { code: string; revision: string | null }
    if (a.revision !== board(disk).revision) throw new ApiError(409, 'Conflict', 'changed')
    disk = a.code
    return { revision: board(disk).revision }
  },
}
const open = () => new CodeFile(api, 'p', board(disk))
beforeEach(() => { disk = null; fail = null })

test('typing is saved after a pause, and typing during a save is saved too', async () => {
  vi.useFakeTimers()
  const f = open()
  expect([f.text, f.state.kind]).toEqual(['start', 'new'])
  f.edit('a')
  expect(disk).toBeNull()
  await vi.advanceTimersByTimeAsync(1000)
  expect([disk, f.state.kind]).toEqual(['a', 'saved'])
  f.edit('b')
  const saving = f.flush()
  f.edit('c')
  await saving
  await vi.advanceTimersByTimeAsync(1000)
  expect([disk, f.state.kind]).toEqual(['c', 'saved'])
  vi.useRealTimers()
})

test('a change by someone else is shown, but never replaces unsaved typing', async () => {
  disk = 'old'
  const f = open()
  disk = 'theirs'
  f.arrive(board(disk))
  expect(f.text).toBe('theirs')

  disk = 'theirs 2'
  f.edit('mine')
  await f.flush()
  expect([f.state.kind, f.text, disk]).toEqual(['conflict', 'mine', 'theirs 2'])
  f.edit('mine 2')
  await f.flush() // waits for the choice
  expect(disk).toBe('theirs 2')
  await f.keepMine(board(disk))
  expect([f.state.kind, disk]).toEqual(['saved', 'mine 2'])
})

test('a failed save keeps the text and can be tried again', async () => {
  const f = open()
  fail = new Error('offline')
  f.edit('x')
  await f.flush()
  expect(f.state).toEqual({ kind: 'failed', why: 'offline' })
  fail = null
  await f.flush()
  expect([disk, f.state.kind]).toEqual(['x', 'saved'])
})
