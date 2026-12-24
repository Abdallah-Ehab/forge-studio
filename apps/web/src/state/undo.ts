import { create } from 'zustand'
import { errorText } from '@/lib/api'
import type { Assembly, Joint, Part, PartInstance } from '@/types/forge'

export type Call = [tool: string, args: object]
/** `id` is the hole or screw that it is about. Made again, that gets another id. */
export interface Step { label: string; back: Call[]; again: Call[]; at: number; id?: string }

/** What the user did by hand in the 3D model, as the calls that take it back and those that do it again. It lives only
 * in this window. */
export const useUndo = create<{ steps: Step[]; undone: Step[]; busy: boolean; error: string | null }>()(() => ({ steps: [], undone: [], busy: false, error: null }))

const MOST = 50
const ONE_GO = 1500 // ms; key presses that follow each other this fast are one move

export function remember(label: string, back: Call[], again: Call[], id?: string): void {
  const { steps } = useUndo.getState()
  const last = steps.at(-1)
  const moved = movedPart(back)
  // The older step already leads back to the place where this move began.
  const same = last && moved !== null && movedPart(last.back) === moved && Date.now() - last.at < ONE_GO
  const next = same ? [...steps.slice(0, -1), { ...last, again, at: Date.now() }] : [...steps, { label, back, again, at: Date.now(), id }].slice(-MOST)
  useUndo.setState({ steps: next, undone: [], error: null })
}

const movedPart = (calls: Call[]): string | null =>
  calls.length === 1 && calls[0]![0] === 'assembly_move_part' ? (calls[0]![1] as { instance_id: string }).instance_id : null

/** Someone else changed the model, or it's another project, so going back could undo their work. */
export function forget(): void {
  const { steps, undone } = useUndo.getState()
  if (steps.length || undone.length) useUndo.setState({ steps: [], undone: [], error: null })
}

type Run = (tool: string, args: object) => Promise<unknown>

/** The id of a hole or screw that a call has just made. */
const madeId = (out: unknown): string | undefined => {
  const o = out as { hole_id?: string; fastening?: { id?: string } } | null | undefined
  return o?.hole_id ?? o?.fastening?.id
}

function renamed(steps: Step[], from: string, to: string): Step[] {
  const calls = (list: Call[]) => list.map(([tool, args]): Call => [tool, Object.fromEntries(Object.entries(args).map(([k, v]) => [k, v === from ? to : v]))])
  return steps.map((s) => ({ ...s, back: calls(s.back), again: calls(s.again), id: s.id === from ? to : s.id }))
}

async function go(run: Run, from: 'steps' | 'undone', sorry: string): Promise<void> {
  const { [from]: list, busy } = useUndo.getState()
  const last = list.at(-1)
  if (!last || busy) return
  useUndo.setState({ busy: true, error: null })
  let error: string | null = null
  let made: string | undefined
  try { for (const [tool, args] of from === 'steps' ? last.back : last.again) made = madeId(await run(tool, args)) ?? made } catch (e) { error = errorText(e, sorry) }
  useUndo.setState((s) => {
    // Also after a failure: a second try would fail the same way and block the older steps.
    let steps = s.steps.filter((x) => x !== last)
    let undone = s.undone.filter((x) => x !== last)
    const done = { ...last, at: 0 } // a move after this is a new step
    // Forgotten meanwhile: another project, or an agent's change.
    if (!error && s[from].includes(last)) { if (from === 'steps') undone = [...undone, done]; else steps = [...steps, done] }
    if (made && last.id && made !== last.id) { steps = renamed(steps, last.id, made); undone = renamed(undone, last.id, made) }
    return { steps, undone, busy: false, error }
  })
}

export const undo = (run: Run): Promise<void> => go(run, 'steps', 'That couldn’t be undone.')
export const redo = (run: Run): Promise<void> => go(run, 'undone', 'That couldn’t be done again.')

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

/** Puts a joint back that is about to be removed, with its motor and the gears that are coupled to it. */
export function putBackJoint(assembly: Assembly, joint: Joint): Call[] {
  const coupled = assembly.joints.filter((j) => j.driver_joint_id === joint.id || j.driven_joint_id === joint.id)
  return [
    ['assembly_add_joint', joint],
    ...coupled.map((j): Call => ['assembly_add_joint', j]),
    ...assembly.actuators.filter((a) => a.joint_id === joint.id).map((a): Call => ['assembly_set_actuator', a]),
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
