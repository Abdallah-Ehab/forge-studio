import type { Gate, Project, Stage } from '@/types/forge'
import { fmtQuantity, isQuantity } from './units'

export type ProjectKind = Project['kind']

export const STAGE: Record<Stage, string> = {
  INTAKE: 'Intake', REQUIREMENTS: 'Requirements', CONCEPT: 'Concept', ELECTRONICS_DESIGN: 'Circuit design',
  ELECTRONICS_SIM: 'Circuit simulation', ACTUATION_SELECTION: 'Mechanism choice', MECH_DESIGN: '3D design',
  MECH_SIM: 'Design checks', OUTPUTS: 'Build files', AWAITING_APPROVAL: 'Waiting for you',
}
export const GATE: Record<Gate, string> = { G1: 'Concept', G2: 'Circuit', G3: 'Mechanism', G4: 'Final design' }

/** The stage groups between gates, in order. */
export const PHASES: { label: string; stages: Stage[]; gate: Gate | null }[] = [
  { label: 'Concept', stages: ['INTAKE', 'REQUIREMENTS', 'CONCEPT'], gate: 'G1' },
  { label: 'Circuit', stages: ['ELECTRONICS_DESIGN', 'ELECTRONICS_SIM'], gate: 'G2' },
  { label: 'Mechanism', stages: ['ACTUATION_SELECTION'], gate: 'G3' },
  { label: 'Final design', stages: ['MECH_DESIGN', 'MECH_SIM'], gate: 'G4' },
  { label: 'Build files', stages: ['OUTPUTS'], gate: null },
]

/** Gates that a kind of project doesn't have, and the requirement tags that Forge can check in it. */
export const KINDS: Record<ProjectKind, { without: Gate[]; checks: string[] }> = {
  full: { without: [], checks: ['electrical', 'motion', 'geometry'] },
  circuit: { without: ['G3', 'G4'], checks: ['electrical'] },
  case: { without: ['G3'], checks: ['electrical', 'geometry'] },
  mechanical: { without: ['G2', 'G3'], checks: ['geometry'] },
}

/** The phases of this project. A circuit project, for example, ends after the circuit. */
export const phasesOf = (kind: ProjectKind | undefined) => PHASES.filter((p) => !p.gate || !KINDS[kind ?? 'full'].without.includes(p.gate))

/** A short plain summary of a tool call's inputs: "C1, demo-capacitor". */
export function describeArgs(args: Record<string, unknown>): string {
  const parts: string[] = []
  for (const [key, v] of Object.entries(args)) {
    if (key === 'revision') continue // it says nothing to a person
    if (typeof v === 'string' && v.length <= 48) parts.push(v)
    else if (typeof v === 'number') parts.push(String(v))
    else if (isQuantity(v)) parts.push(fmtQuantity(v))
    else if (Array.isArray(v) && v.length && v.every((x) => typeof x === 'string')) parts.push((v as string[]).slice(0, 4).join(' to '))
    if (parts.length === 2) break
  }
  return parts.join(', ')
}

/** "stall_torque" -> "Stall torque" */
export function humanize(key: string): string {
  const s = key.replace(/[_-]+/g, ' ').trim()
  return s.charAt(0).toUpperCase() + s.slice(1)
}

/** 'PLA' and 'Stainless steel' for pla and stainless_steel. */
export const materialName = (m: string): string => (/^(pla|petg|abs|asa|tpu)$/i.test(m) ? m.toUpperCase() : humanize(m))
