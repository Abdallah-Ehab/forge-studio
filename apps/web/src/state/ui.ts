import { create } from 'zustand'
import type { Trace } from '@/components/Scope'
import type { StudioState } from './reducer'
import { fromSpot, type Pointer } from '@/lib/spot'
import type { Circuit, ForgeEvent, SimRun, Spot } from '@/types/forge'

export const TABS = [
  { id: 'requirements', label: 'Requirements' },
  { id: 'circuit', label: 'Circuit' },
  { id: 'code', label: 'Code' },
  { id: 'mechanism', label: 'Mechanism' },
  { id: 'cad', label: '3D model' },
  { id: 'motion', label: 'Motion sim' },
  { id: 'print', label: 'Print' },
  { id: 'build', label: 'Build guide' },
] as const
/** A circuit project has no 3D tabs and a mechanical one no circuit tabs, unless there is such work from before. */
export const tabsOf = (s: StudioState) => {
  const kind = s.project?.kind
  const hidden = kind === 'circuit' && s.partOrder.length === 0 ? ['mechanism', 'cad', 'motion', 'print']
    : kind === 'case' ? ['mechanism', 'motion']
    : kind === 'mechanical' ? [...(s.circuit?.components.length ? [] : ['circuit', 'code']), 'mechanism', 'motion'] : []
  return TABS.filter((t) => !hidden.includes(t.id))
}
export type Tab = (typeof TABS)[number]['id']

export type Selection =
  | { kind: 'component'; id: string } | { kind: 'net'; id: string }
  | { kind: 'instance'; id: string } | { kind: 'requirement'; id: string } | { kind: 'run'; id: string }

interface UiState {
  tab: Tab
  /** The workspace switches to whatever the agent is working on, until the user picks a tab. */
  follow: boolean
  selection: Selection | null
  /** The circuit tab: the user's draft, the design when it differs from the draft, recorded runs, the breadboard, or the circuit board. */
  circuitMode: 'edit' | 'design' | 'runs' | 'breadboard' | 'board'
  /** What the circuit tab shows for editing, so that the inspector can describe it. */
  draft: Circuit | null
  /** Goes up when something else than the circuit tab has changed the draft. */
  redraw: number
  /** The project is a lesson. */
  lesson: boolean
  /** The marked place in the 3D model. */
  spot: Pointer | null
  /** Joints that the user is trying out in the 3D model: how far each one is, in degrees or mm. */
  tried: Record<string, number>
  /** The axis of a joint that the user is about to add, in mm. */
  axisPlan: { instance: string; at: [number, number, number]; axis: [number, number, number] } | null
  /** The strength test that the 3D model shows. */
  strengthRun: string | null
  /** A board whose code should start running in the circuit as soon as that is on the screen. */
  liveCode: string | null
  spiceRun: string | null
  motionRun: string | null
  compareRun: string | null
  /** The motion tab: the machine that runs live, instead of recorded runs. Null until something decides it. */
  motionLive: boolean | null
  focusProposal: string | null
  /** Scope channels the user picked, or null for the defaults. Shared by runs, so before and after compare directly. */
  scope: { volts: Trace[]; amps: Trace[] } | null
  setTab: (t: Tab) => void
  setFollow: (f: boolean) => void
  select: (s: Selection | null) => void
  set: (p: Partial<Pick<UiState, 'circuitMode' | 'draft' | 'redraw' | 'lesson' | 'spot' | 'tried' | 'axisPlan' | 'strengthRun' | 'liveCode' | 'spiceRun' | 'motionRun' | 'compareRun' | 'motionLive' | 'focusProposal' | 'tab' | 'follow' | 'scope'>>) => void
  openRun: (run: SimRun) => void
  showSpot: (s: Spot) => void
  reset: () => void
}

const blank = {
  tab: 'requirements' as Tab, follow: true, selection: null, circuitMode: 'edit' as const, draft: null, redraw: 0, lesson: false, spot: null, tried: {}, axisPlan: null, strengthRun: null, liveCode: null, spiceRun: null, motionRun: null, compareRun: null, motionLive: null,
  focusProposal: null, scope: null,
}

export const isSpice = (r: { kind: string }): boolean => r.kind.startsWith('spice')

export const useUi = create<UiState>()((set) => ({
  ...blank,
  setTab: (tab) => set({ tab, follow: false }),
  setFollow: (follow) => set({ follow }),
  select: (selection) => set({ selection }),
  set: (p) => set(p),
  showSpot: (s) => set({ tab: 'cad', follow: false, spot: fromSpot(s), selection: { kind: 'instance', id: s.instance_id ?? s.part_id } }),
  openRun: (run) => {
    const selection = { kind: 'run' as const, id: run.id }
    if (isSpice(run)) set({ tab: 'circuit', circuitMode: 'runs', spiceRun: run.id, selection, follow: false })
    else if (run.kind === 'mujoco' || run.kind === 'cosim') {
      set({ tab: 'motion', motionRun: run.id, compareRun: null, motionLive: false, selection, follow: false })
    } else if (run.kind === 'geometry') set({ tab: 'cad', selection, follow: false })
    else if (run.kind === 'strength') set({ tab: 'cad', strengthRun: run.id, selection, follow: false })
    else set({ selection, follow: false })
  },
  reset: () => set(blank),
}))

/** The tab that shows what this event changed, if any. */
export function tabFor(e: ForgeEvent): Tab | null {
  if (e.actor === 'user' && (e.type === 'proposal.created' || e.type === 'requirements.changed')) return null // they know where they want to be
  if (e.type.startsWith('requirements.')) return 'requirements'
  if (e.type.startsWith('circuit.') || e.type === 'draft.changed') return 'circuit'
  if (e.type === 'board.changed' || e.type === 'breadboard.changed') return e.actor === 'user' ? null : 'circuit'
  if (e.type === 'firmware.changed') return e.actor === 'user' ? null : 'code'
  if (e.type.startsWith('cad.') || e.type === 'assembly.changed' || e.type === 'variants.changed') return 'cad'
  if (e.type === 'print.changed') return e.actor === 'user' ? null : 'print'
  if (e.type === 'sim.started' && e.data.kind === 'cosim') return 'motion'
  if (e.type === 'sim.started' && e.data.circuit) return null // the user saved a run of their draft
  if (e.type === 'sim.started') return isSpice(e.data) ? 'circuit' : e.data.kind === 'mujoco' ? 'motion' : e.data.kind === 'geometry' || e.data.kind === 'strength' ? 'cad' : null
  if (e.type === 'proposal.created') {
    return e.data.gate === 'G1' ? 'requirements' : e.data.gate === 'G3' ? 'mechanism' : null
  }
  return null
}
