import { create } from 'zustand'
import { errorText } from '@/lib/api'
import type { Assembly, Part, PartInstance } from '@/types/forge'

export type Call = [tool: string, args: object]
export interface Step { label: string; calls: Call[]; at: number }

/** What the user did by hand in the 3D model, as the calls that take it back. It lives only in this window. */
export const useUndo = create<{ steps: Step[]; busy: boolean; error: string | null }>()(() => ({ steps: [], busy: false, error: null }))

const MOST = 50
const ONE_GO = 1500 // ms; key presses that follow each other this fast are one move

export function remember(label: string, calls: Call[]): void {
  const { steps } = useUndo.getState()
  const last = steps.at(-1)
  const id = movedPart(calls)
  // The older step already leads back to the place where this move began.
  const same = last && id !== null && movedPart(last.calls) === id && Date.now() - last.at < ONE_GO
  const next = same ? [...steps.slice(0, -1), { ...last, at: Date.now() }] : [...steps, { label, calls, at: Date.now() }].slice(-MOST)
  useUndo.setState({ steps: next, error: null })
}

const movedPart = (calls: Call[]): string | null =>
  calls.length === 1 && calls[0]![0] === 'assembly_move_part' ? (calls[0]![1] as { instance_id: string }).instance_id : null

/** Someone else changed the model, or it's another project, so going back could undo their work. */
export function forget(): void { if (useUndo.getState().steps.length) useUndo.setState({ steps: [], error: null }) }

export async function undo(call: (tool: string, args: object) => Promise<unknown>): Promise<void> {
  const { steps, busy } = useUndo.getState()
  const last = steps.at(-1)
  if (!last || busy) return
  useUndo.setState({ busy: true, error: null })
  let error: string | null = null
  try { for (const [tool, args] of last.calls) await call(tool, args) } catch (e) { error = errorText(e, 'That couldn’t be undone.') }
  // Also after a failure: a second try would fail the same way and block the older steps.
  useUndo.setState((s) => ({ steps: s.steps.filter((x) => x !== last), busy: false, error }))
}

/** Puts a part back that is about to be removed, with the joints, motors and loads that go away with it. */
export function putBack(assembly: Assembly, instance: PartInstance): Call[] {
  const gone = new Set(assembly.joints.filter((j) => j.parent === instance.id || j.child === instance.id).map((j) => j.id))
  for (const j of assembly.joints) if (gone.has(j.driver_joint_id ?? '') || gone.has(j.driven_joint_id ?? '')) gone.add(j.id)
  const joints = assembly.joints.filter((j) => gone.has(j.id))
  const couples = (j: (typeof joints)[number]) => (j.driver_joint_id ? 1 : 0) // these need the joints that they couple
  return [
    ['assembly_add_part', instance],
    ...joints.sort((a, b) => couples(a) - couples(b)).map((j): Call => ['assembly_add_joint', j]),
    ...assembly.actuators.filter((a) => gone.has(a.joint_id)).map((a): Call => ['assembly_set_actuator', a]),
    ...assembly.loads.filter((l) => l.instance_id === instance.id).map((l): Call => ['assembly_set_load', l]),
  ]
}

const BEYOND = 0.5 // mm; saved holes begin this far above the face, see handmade.py

/** Drills a hole again that was drilled by hand and is about to be filled. */
export function drillAgain(part: Part, id: string): Call | null {
  const hole = part.holes?.find((h) => h.fastening === id)
  if (!hole) return null
  const [from, to] = [hole.start.value, hole.end.value]
  const length = Math.hypot(...to.map((v, i) => v - from[i]!))
  const point = from.map((v, i) => v + ((to[i]! - v) / length) * BEYOND)
  return ['cad_drill_hole', { part_id: part.id, point: { value: point, unit: hole.start.unit }, diameter: hole.diameter, depth: { value: length - BEYOND, unit: hole.start.unit } }]
}
