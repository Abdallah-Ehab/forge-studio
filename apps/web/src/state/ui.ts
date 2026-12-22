import { create } from 'zustand'
import type { Trace } from '@/components/Scope'
import type { ForgeEvent, SimRun } from '@/types/forge'

export const TABS = [
  { id: 'requirements', label: 'Requirements' },
  { id: 'schematic', label: 'Schematic' },
  { id: 'circuit', label: 'Circuit sim' },
  { id: 'bench', label: 'Live circuit' },
  { id: 'mechanism', label: 'Mechanism' },
  { id: 'cad', label: '3D model' },
  { id: 'motion', label: 'Motion sim' },
] as const
export type Tab = (typeof TABS)[number]['id']

export type Selection =
  | { kind: 'component'; id: string } | { kind: 'net'; id: string }
  | { kind: 'instance'; id: string } | { kind: 'requirement'; id: string } | { kind: 'run'; id: string }

interface UiState {
  tab: Tab
  /** The workspace switches to whatever the agent is working on, until the user picks a tab. */
  follow: boolean
  selection: Selection | null
  spiceRun: string | null
  motionRun: string | null
  compareRun: string | null
  focusProposal: string | null
  /** Scope channels the user picked, or null for the defaults. Shared by runs, so before and after compare directly. */
  scope: { volts: Trace[]; amps: Trace[] } | null
  setTab: (t: Tab) => void
  setFollow: (f: boolean) => void
  select: (s: Selection | null) => void
  set: (p: Partial<Pick<UiState, 'spiceRun' | 'motionRun' | 'compareRun' | 'focusProposal' | 'tab' | 'scope'>>) => void
  openRun: (run: SimRun) => void
  reset: () => void
}

const blank = {
  tab: 'requirements' as Tab, follow: true, selection: null, spiceRun: null, motionRun: null, compareRun: null,
  focusProposal: null, scope: null,
}

export const isSpice = (r: { kind: string }): boolean => r.kind.startsWith('spice')

export const useUi = create<UiState>()((set) => ({
  ...blank,
  setTab: (tab) => set({ tab, follow: false }),
  setFollow: (follow) => set({ follow }),
  select: (selection) => set({ selection }),
  set: (p) => set(p),
  openRun: (run) => {
    const selection = { kind: 'run' as const, id: run.id }
    if (isSpice(run)) set({ tab: 'circuit', spiceRun: run.id, selection, follow: false })
    else if (run.kind === 'mujoco' || run.kind === 'cosim') {
      set({ tab: 'motion', motionRun: run.id, compareRun: null, selection, follow: false })
    } else set({ selection, follow: false })
  },
  reset: () => set(blank),
}))

/** The tab that shows what this event changed, if any. */
export function tabFor(e: ForgeEvent): Tab | null {
  if (e.type.startsWith('requirements.')) return 'requirements'
  if (e.type.startsWith('circuit.')) return 'schematic'
  if (e.type.startsWith('cad.') || e.type === 'assembly.changed') return 'cad'
  if (e.type === 'sim.started') return isSpice(e.data) ? 'circuit' : e.data.kind === 'mujoco' ? 'motion' : null
  if (e.type === 'proposal.created') {
    return e.data.gate === 'G1' ? 'requirements' : e.data.gate === 'G3' ? 'mechanism' : null
  }
  return null
}
