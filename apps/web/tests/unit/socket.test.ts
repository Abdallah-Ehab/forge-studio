import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { EventSocket, type ConnState, type SocketLike } from '@/lib/socket'
import type { ForgeEvent } from '@/types/forge'

const ev = (seq: number) => ({ seq, ts: '2026-01-01T00:00:00Z', project_id: 'p', type: 'agent.message', actor: 'agent', data: { text: `m${seq}`, message_id: null, final: true } })

beforeEach(() => { vi.useFakeTimers() })
afterEach(() => { vi.useRealTimers() })

function setup() {
  const socks: (SocketLike & { path: string })[] = []
  const got: number[] = []
  const states: ConnState[] = []
  const s = new EventSocket({
    projectId: 'p', baseDelay: 100,
    factory: (path) => { const k = { path, onopen: null, onmessage: null, onclose: null, close() {} }; socks.push(k); return k },
    onEvents: (e: ForgeEvent[]) => got.push(...e.map((x) => x.seq)),
    onState: (x) => states.push(x),
  })
  s.start()
  const send = (i: number, ...seqs: number[]) => seqs.forEach((q) => socks[i]!.onmessage?.({ data: JSON.stringify(ev(q)) }))
  return { s, socks, got, states, send }
}

it('resumes from the last seq and applies no event twice', () => {
  const { socks, got, send, states } = setup()
  expect(socks[0]!.path).toBe('/ws/projects/p?since=0')
  send(0, 1, 2, 3)
  socks[0]!.onclose?.({ code: 1006 }) // drops before the batch is flushed
  vi.advanceTimersByTime(300)
  expect(socks[1]!.path).toBe('/ws/projects/p?since=3')
  socks[1]!.onopen?.(undefined as never)
  send(1, 2, 3, 4, 5) // an overlapping replay
  vi.advanceTimersByTime(50)
  expect(got).toEqual([1, 2, 3, 4, 5])
  expect(states.at(-1)).toBe('open')
})

it('ignores messages from a replaced connection, and anything malformed', () => {
  const { socks, got, send } = setup()
  socks[0]!.onclose?.({})
  vi.advanceTimersByTime(300)
  send(0, 1)
  socks[1]!.onmessage?.({ data: 'not json' })
  socks[1]!.onmessage?.({ data: '{"seq":"x"}' })
  send(1, 1)
  vi.advanceTimersByTime(50)
  expect(got).toEqual([1])
})

it('backs off, and stops retrying when the project does not exist', () => {
  const { socks, states } = setup()
  socks[0]!.onclose?.({})
  vi.advanceTimersByTime(130)
  socks[1]!.onclose?.({})
  vi.advanceTimersByTime(130)
  expect(socks).toHaveLength(2) // the second wait is longer
  vi.advanceTimersByTime(200)
  expect(socks).toHaveLength(3)
  socks[2]!.onclose?.({ code: 4404 })
  vi.advanceTimersByTime(60_000)
  expect(socks).toHaveLength(3)
  expect(states.at(-1)).toBe('missing')
})
