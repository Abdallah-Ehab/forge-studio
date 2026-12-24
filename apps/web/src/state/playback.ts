import { useSyncExternalStore } from 'react'
import type { RunFrames } from '@/lib/frames'

const FPS = 60

/**
 * Playback clock for one recorded run. Lives outside React: canvases read `t` every animation frame, and React only
 * hears about play, pause, speed and run changes.
 * Frames are recorded at 60 per second of playback, so 1x advances 60 frames per second.
 */
export class Playback {
  t = 0
  playing = false
  speed = 1
  loop = true
  /** Without `loop`: where to go back to at the end. At the end itself, time stands still but keeps ticking. */
  tail: number | null = null
  /** Live: seconds of simulated time per second. Time then waits at the end for more samples. */
  live: number | null = null
  run: RunFrames | undefined
  private last = 0
  private raf = 0
  private tickers = new Set<(t: number, wallDt: number) => void>()
  private listeners = new Set<() => void>()
  private snap = { playing: false, ended: false, speed: 1, loop: true, runId: '' }

  get duration(): number { return this.run?.duration ?? 0 }

  setRun(run: RunFrames | undefined, autoplay = true): void {
    if (run === this.run) return
    this.run = run
    this.t = 0
    this.playing = !!run && autoplay
    this.notify()
    this.kick()
  }
  toggle(): void {
    const over = !this.loop && this.t >= this.duration
    const ended = this.ended
    if (over && (ended || !this.playing)) this.t = 0
    this.playing = ended || !this.playing
    this.notify()
    this.kick()
  }
  /** Standing still at the end, with the current still flowing. */
  get ended(): boolean { return this.playing && !this.loop && this.live === null && this.tail !== null && this.tail >= this.duration && this.t >= this.duration }
  pause(): void { if (this.playing) { this.playing = false; this.notify(); this.kick() } }
  seek(t: number): void {
    this.t = Math.min(this.duration, Math.max(0, t))
    if (this.ended !== this.snap.ended) this.notify()
    this.kick()
  }
  stepFrames(n: number): void { this.pause(); this.seek(this.t + n * (this.run?.dt ?? 0)) }
  setSpeed(speed: number): void { this.speed = speed; this.notify() }
  setLoop(loop: boolean): void { this.loop = loop; this.notify() }

  /** Seconds of simulated time per second of watching. */
  get rate(): number { return this.live ?? (this.run?.dt ?? 0) * FPS * this.speed }

  /** Called on every animation frame while playing, and once after any change. */
  onTick(fn: (t: number, wallDt: number) => void): () => void {
    this.tickers.add(fn)
    this.kick()
    return () => { this.tickers.delete(fn) }
  }

  /** Like `onTick`, but at most 15 times a second while playing. For text, which costs a layout and can't be read faster. */
  onReadout(fn: (t: number) => void): () => void {
    let next = 0
    return this.onTick((t) => {
      const now = performance.now()
      if (this.playing && now < next) return
      next = now + 1000 / 15
      fn(t)
    })
  }

  /** Draw once more, for example after a resize or when new frames arrive. */
  kick = (): void => { if (!this.raf && typeof requestAnimationFrame === 'function') this.raf = requestAnimationFrame(this.frame) }

  private frame = (now: number): void => {
    this.raf = 0
    const wall = this.last ? Math.min(0.1, (now - this.last) / 1000) : 0
    this.last = this.playing ? now : 0
    if (this.playing) this.advance(wall)
    for (const fn of this.tickers) fn(this.t, this.playing ? wall : 0)
    if (this.playing && this.tickers.size) this.kick()
    else this.last = 0
  }

  advance(wall: number): void {
    const d = this.duration
    if (d <= 0) return
    this.t += wall * this.rate
    if (this.t < d) return
    if (this.live !== null) { this.t = d; return }
    if (this.tail !== null && !this.loop) {
      this.t = this.tail < d ? this.tail + ((this.t - d) % (d - this.tail)) : d
      if (this.ended !== this.snap.ended) this.notify()
      return
    }
    if (this.loop) this.t %= d
    else { this.t = d; this.playing = false; this.notify() }
  }

  private notify(): void {
    this.snap = { playing: this.playing, ended: this.ended, speed: this.speed, loop: this.loop, runId: this.run?.runId ?? '' }
    this.listeners.forEach((l) => l())
  }
  private subscribe = (l: () => void): (() => void) => { this.listeners.add(l); return () => this.listeners.delete(l) }
  private getSnap = () => this.snap
  use(): { playing: boolean; ended: boolean; speed: number; loop: boolean; runId: string } { return useSyncExternalStore(this.subscribe, this.getSnap) }
}

export const spicePlayback = new Playback()
export const motionPlayback = new Playback()
/** The whole machine, live. */
export const machinePlayback = new Playback()
machinePlayback.loop = false
/** What displays showed while code ran. */
export const codePlayback = new Playback()
codePlayback.loop = false
export const benchPlayback = new Playback()
benchPlayback.loop = false
benchPlayback.setSpeed(2)
