import { create } from 'zustand'
import { Api, browserApi } from '@/lib/api'
import { frameStore } from '@/lib/frames'
import { browserSocket, EventSocket, type ConnState, type SocketFactory } from '@/lib/socket'
import type { ForgeEvent } from '@/types/forge'
import { applyEvents, initialState, type StudioState } from './reducer'
import { tabFor, useUi } from './ui'
import { forget } from './undo'

interface Store {
  /** What the views show: the live state, or a past moment while the session is replayed. */
  view: StudioState
  live: StudioState
  conn: ConnState
  projectId: string | null
  replay: { index: number; total: number; playing: boolean } | null
}

export const useStudio = create<Store>()(() => ({
  view: initialState(), live: initialState(), conn: 'closed', projectId: null, replay: null,
}))

export let api: Api = browserApi
let factory: SocketFactory = browserSocket
let socket: EventSocket | null = null
let log: ForgeEvent[] = []
let replayTimer: ReturnType<typeof setTimeout> | null = null

export function setTransport(a: Api, f: SocketFactory): void { api = a; factory = f }

const LIVE_WINDOW = 5_000

function receive(events: ForgeEvent[]): void {
  for (const e of events) if (e.type === 'sim.frame_batch') frameStore.append(e.data)
  // The samples live in the frame store; keeping the base64 too would double the memory.
  const slim = events.map((e) => (e.type === 'sim.frame_batch' ? { ...e, data: { ...e.data, frames: '' } } : e))
  log = log.concat(slim)

  // History sent on connect must not animate or move the user around; only recent events are live.
  const now = Date.now()
  const split = slim.findIndex((e) => now - Date.parse(e.ts) < LIVE_WINDOW)
  const old = split < 0 ? slim : slim.slice(0, split)
  const recent = split < 0 ? [] : slim.slice(split)
  let live = useStudio.getState().live
  const first = live.lastSeq === 0
  if (old.length) live = applyEvents(live, old)
  if (recent.length) live = applyEvents(live, recent, now)
  if (recent.some((e) => e.actor !== 'user' && (e.type === 'assembly.changed' || e.type.startsWith('cad.')))) forget()
  const replaying = useStudio.getState().replay !== null
  useStudio.setState(replaying ? { live } : { live, view: live })
  if (!replaying && useUi.getState().follow) follow(recent.length ? recent : first ? old : [])
}

function follow(events: ForgeEvent[]): void {
  for (let i = events.length - 1; i >= 0; i--) {
    const e = events[i]!
    const tab = tabFor(e)
    if (!tab) continue
    const ui = useUi.getState()
    if (e.type === 'sim.started') ui.set(tab === 'circuit' ? { tab, circuitMode: 'runs', spiceRun: e.data.run_id } : { tab, motionRun: e.data.run_id })
    else ui.set(tab === 'circuit' ? { tab, circuitMode: e.type === 'board.changed' ? 'board' : e.type === 'breadboard.changed' ? 'breadboard' : 'edit' } : { tab })
    return
  }
}

export function openProject(id: string): void {
  closeProject()
  useStudio.setState({ projectId: id, conn: 'connecting' })
  socket = new EventSocket({
    projectId: id, factory, onEvents: receive, onState: (conn) => useStudio.setState({ conn }),
  })
  socket.start()
  // Only a fallback: the event log normally carries the project, and is newer.
  api.project(id).then(
    (project) => {
      const st = useStudio.getState()
      if (st.projectId !== id || st.live.project) return
      const live = { ...st.live, project }
      useStudio.setState(st.replay ? { live } : { live, view: live })
    },
    () => undefined, // the connection state already reports an unreachable server
  )
}

export function closeProject(): void {
  socket?.stop()
  socket = null
  log = []
  if (replayTimer) clearTimeout(replayTimer)
  replayTimer = null
  frameStore.clear()
  forget()
  useUi.getState().reset()
  useStudio.setState({ view: initialState(), live: initialState(), projectId: null, replay: null, conn: 'closed' })
}

// --- Session replay: feeds the recorded events through the same reducer ---------------------------

const MAX_GAP = 500

function step(): void {
  const { replay, view } = useStudio.getState()
  if (!replay?.playing) return
  const e = log[replay.index]
  if (!e) { useStudio.setState({ replay: { ...replay, playing: false } }); return }
  useStudio.setState({ view: applyEvents(view, [e], Date.now()), replay: { ...replay, index: replay.index + 1, total: log.length } })
  if (useUi.getState().follow) follow([e])
  const next = log[replay.index + 1]
  const gap = next ? Date.parse(next.ts) - Date.parse(e.ts) : 0
  replayTimer = setTimeout(step, Math.min(MAX_GAP, Math.max(20, gap)))
}

export function startReplay(): void {
  if (replayTimer) clearTimeout(replayTimer)
  useUi.setState({ follow: true, selection: null })
  useStudio.setState({ view: initialState(), replay: { index: 0, total: log.length, playing: true } })
  step()
}

export function toggleReplay(): void {
  const r = useStudio.getState().replay
  if (!r) return
  if (replayTimer) clearTimeout(replayTimer)
  useStudio.setState({ replay: { ...r, playing: !r.playing } })
  step()
}

export function seekReplay(index: number): void {
  const r = useStudio.getState().replay
  if (!r) return
  const view = applyEvents(initialState(), log.slice(0, index))
  useStudio.setState({ view, replay: { ...r, index, total: log.length } })
}

export function stopReplay(): void {
  if (replayTimer) clearTimeout(replayTimer)
  replayTimer = null
  useStudio.setState((s) => ({ view: s.live, replay: null }))
}
