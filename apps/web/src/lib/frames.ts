import type { FrameBatch } from '@/types/forge'

export function decodeFrames(b64: string): Float32Array {
  const bin = atob(b64)
  const n = bin.length & ~3
  const bytes = new Uint8Array(n)
  for (let i = 0; i < n; i++) bytes[i] = bin.charCodeAt(i)
  return new Float32Array(bytes.buffer)
}

export function encodeFrames(a: Float32Array): string {
  const bytes = new Uint8Array(a.buffer, a.byteOffset, a.byteLength)
  let s = ''
  for (let i = 0; i < bytes.length; i += 0x8000) s += String.fromCharCode(...bytes.subarray(i, i + 0x8000))
  return btoa(s)
}

/** All frames received for one run, kept outside React as one growing row-major array. */
export class RunFrames {
  readonly index = new Map<string, number>()
  readonly width: number
  data: Float32Array
  count = 0
  version = 0

  constructor(readonly runId: string, readonly kind: string, readonly channels: string[],
    readonly t0: number, readonly dt: number) {
    channels.forEach((c, i) => this.index.set(c, i))
    this.width = channels.length
    this.data = new Float32Array(this.width * 1024)
  }

  get duration(): number { return Math.max(0, this.count - 1) * this.dt }

  append(batch: FrameBatch): void {
    const rows = decodeFrames(batch.frames)
    const n = this.width ? Math.floor(rows.length / this.width) : 0
    // Position by time, so batches that arrive out of order still land in the right place.
    const start = Math.round((batch.t0 - this.t0) / this.dt)
    if (start < 0) return // earlier than the first batch; events are ordered, so this is a malformed run
    const need = (start + n) * this.width
    if (need > this.data.length) {
      const grown = new Float32Array(Math.max(need, this.data.length * 2))
      grown.set(this.data.subarray(0, this.count * this.width))
      this.data = grown
    }
    this.data.set(rows.subarray(0, n * this.width), start * this.width)
    this.count = Math.max(this.count, start + n)
    this.version++
  }

  /** Forgets everything after time t. */
  truncate(t: number): void {
    this.count = Math.min(this.count, Math.max(1, Math.floor(t / this.dt + 1e-6) + 1))
    this.version++
  }

  /** Adds samples of another run of the same circuit, which starts at `from`, up to time `to`. It may have another rate. */
  extend(other: RunFrames, from: number, to: number): void {
    const end = Math.floor(Math.min(to, from + other.duration) / this.dt + 1e-6) + 1
    if (end * this.width > this.data.length) {
      const grown = new Float32Array(Math.max(end * this.width, this.data.length * 2))
      grown.set(this.data.subarray(0, this.count * this.width))
      this.data = grown
    }
    for (let i = this.count; i < end; i++) for (let c = 0; c < this.width; c++) this.data[i * this.width + c] = other.at(c, i * this.dt - from)
    this.count = Math.max(this.count, end)
    this.version++
  }

  /** Linear interpolation at run time t (seconds from the first frame). NaN when there is no such channel. */
  at(ch: number | undefined, t: number): number {
    if (ch === undefined || this.count === 0) return NaN
    const x = Math.min(this.count - 1, Math.max(0, t / this.dt))
    const i = Math.floor(x)
    const a = this.data[i * this.width + ch]!
    if (i + 1 >= this.count) return a
    return a + (this.data[(i + 1) * this.width + ch]! - a) * (x - i)
  }

  value(name: string, t: number): number { return this.at(this.index.get(name), t) }

  column(name: string): Float32Array {
    const ch = this.index.get(name)
    const out = new Float32Array(this.count)
    if (ch === undefined) return out.fill(NaN)
    for (let i = 0; i < this.count; i++) out[i] = this.data[i * this.width + ch]!
    return out
  }

  range(prefix: string): [number, number] {
    let lo = Infinity
    let hi = -Infinity
    this.channels.forEach((c, ch) => {
      if (!c.startsWith(prefix)) return
      for (let i = 0; i < this.count; i++) {
        const v = this.data[i * this.width + ch]!
        if (v < lo) lo = v
        if (v > hi) hi = v
      }
    })
    return lo <= hi ? [lo, hi] : [0, 1]
  }
}

export class FrameStore {
  private runs = new Map<string, RunFrames>()
  private listeners = new Set<() => void>()
  version = 0

  get(runId: string | null | undefined): RunFrames | undefined { return runId ? this.runs.get(runId) : undefined }

  append(b: FrameBatch): void {
    let run = this.runs.get(b.run_id)
    if (!run) {
      run = new RunFrames(b.run_id, b.kind, b.channels, b.t0, b.dt)
      this.runs.set(b.run_id, run)
    } else if (run.width !== b.channels.length) return // malformed batch: never misread columns
    run.append(b)
    this.version++
    this.listeners.forEach((l) => l())
  }

  clear(): void { this.runs.clear(); this.version++; this.listeners.forEach((l) => l()) }
  subscribe = (l: () => void): (() => void) => { this.listeners.add(l); return () => this.listeners.delete(l) }
  getVersion = (): number => this.version
}

export const frameStore = new FrameStore()
