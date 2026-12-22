import type { ForgeEvent } from '@/types/forge'

export type ConnState = 'connecting' | 'open' | 'reconnecting' | 'closed' | 'missing'

/** The part of WebSocket this client uses, so mock mode and tests can supply their own. */
export interface SocketLike {
  onopen: ((e: never) => void) | null
  onmessage: ((e: { data: unknown }) => void) | null
  onclose: ((e: { code?: number }) => void) | null
  close(): void
}
export type SocketFactory = (path: string) => SocketLike

export const browserSocket: SocketFactory = (path) =>
  new WebSocket(`${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}${path}`) as unknown as SocketLike

const NOT_FOUND = 4404

export interface EventSocketOptions {
  projectId: string
  factory: SocketFactory
  onEvents: (events: ForgeEvent[]) => void
  onState?: (s: ConnState) => void
  baseDelay?: number
  maxDelay?: number
}

/**
 * Event stream with resume. Reconnects ask for `?since=<last seq>`, and events at or below the last
 * applied seq are dropped, so an overlapping replay never applies an event twice.
 * Messages are grouped per ~frame: a long replay costs a few renders rather than thousands.
 */
export class EventSocket {
  lastSeq = 0
  private sock: SocketLike | null = null
  private attempts = 0
  private retry: ReturnType<typeof setTimeout> | null = null
  private flushTimer: ReturnType<typeof setTimeout> | null = null
  private queue: ForgeEvent[] = []
  private stopped = false

  constructor(private readonly o: EventSocketOptions) {}

  start(): void { this.stopped = false; this.connect() }

  stop(): void {
    this.stopped = true
    if (this.retry) clearTimeout(this.retry)
    if (this.flushTimer) clearTimeout(this.flushTimer)
    this.queue = []
    this.sock?.close()
    this.sock = null
    this.o.onState?.('closed')
  }

  private connect(): void {
    this.o.onState?.(this.attempts || this.lastSeq ? 'reconnecting' : 'connecting')
    const s = this.o.factory(`/ws/projects/${encodeURIComponent(this.o.projectId)}?since=${this.lastSeq}`)
    this.sock = s
    s.onopen = () => { if (s === this.sock) { this.attempts = 0; this.o.onState?.('open') } }
    s.onmessage = (m) => { if (s === this.sock) this.receive(m.data) }
    s.onclose = (e) => {
      if (this.stopped || s !== this.sock) return
      this.sock = null
      if (e?.code === NOT_FOUND) { this.o.onState?.('missing'); return } // retrying can't help
      const max = this.o.maxDelay ?? 10_000
      const delay = Math.min(max, (this.o.baseDelay ?? 400) * 2 ** this.attempts++)
      this.o.onState?.('reconnecting')
      this.retry = setTimeout(() => this.connect(), delay * (0.75 + Math.random() * 0.5))
    }
  }

  private receive(raw: unknown): void {
    if (typeof raw !== 'string') return
    let msg: unknown
    try { msg = JSON.parse(raw) } catch { return }
    for (const e of (Array.isArray(msg) ? msg : [msg]) as ForgeEvent[]) {
      if (typeof e?.seq !== 'number' || typeof e.type !== 'string' || e.seq <= this.lastSeq) continue
      this.lastSeq = e.seq
      this.queue.push(e)
    }
    if (this.queue.length && !this.flushTimer) {
      this.flushTimer = setTimeout(() => {
        this.flushTimer = null
        const batch = this.queue
        this.queue = []
        this.o.onEvents(batch)
      }, 16)
    }
  }
}
