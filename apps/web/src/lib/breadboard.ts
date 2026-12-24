export interface HoleAt { board: number; name: string; beside_row: 'a' | 'j' | null; near: number | null }
export interface Leg { pin: string | null; pad: string; hole: HoleAt; net: string | null }
export interface BreadboardPart { ref: string; component_id: string; name: string; value: string; form: string; legs: Leg[]; bands: string[] }
export interface BesidePart { ref: string; name: string; pins: string[]; why: string; how: string; needs_adapter: boolean }
export interface WireEndAt { hole: HoleAt | null; ref: string | null; pin: string | null }
export interface JumperWire { net: string; color: string; a: WireEndAt; b: WireEndAt }
export interface BreadboardStep { kind: 'part' | 'wire'; title: string; text: string[]; refs: string[]; wire: number | null; holes: HoleAt[] }
export type BoardSize = 'half' | 'full'
export interface BreadboardPlan {
  size: BoardSize; boards: number; parts: BreadboardPart[]; beside: BesidePart[]; wires: JumperWire[]; steps: BreadboardStep[]; warnings: string[]; notes: string[]
}
export interface Breadboard {
  exists: boolean; from_draft: boolean; stale: boolean; changes: string[]; board: string; plan: BreadboardPlan | null
  check: { ok: boolean; connections: number; missing: string[]; shorts: string[]; mistakes: string[] } | null
  not_checked: string[]; sources: string[]; drawing: string | null
}

/** Names exactly one hole, like `data-hole` in the drawing: `1:e12`, or `1:+a7` on a rail. */
export const holeKey = (h: HoleAt): string => `${h.board}:${h.beside_row ? `${h.name[0]}${h.beside_row}${h.near}` : h.name}`

/** What a tick belongs to. It names the thing, so ticks survive when a step comes before it. */
export const stepKey = (s: BreadboardStep): string => `breadboard:${s.title}:${s.text.join('|')}`

/** The holes that metal inside the breadboard connects with this one, among those of the drawing. */
export function sameStrip(key: string, size: BoardSize): (other: string) => boolean {
  const place = (k: string): string => {
    const [board, name] = k.split(':') as [string, string]
    const rail = /^([+-][aj])(\d+)$/.exec(name)
    // Rails of large boards may be interrupted in the middle.
    if (rail) return `${board} ${rail[1]} ${size === 'full' && Number(rail[2]) > 32 ? 1 : 0}`
    return `${board} ${name[0]! <= 'e' ? 'a' : 'f'} ${name.slice(1)}`
  }
  const mine = place(key)
  return (other) => place(other) === mine
}

export interface HoleFacts { name: string; strip: string; net: string | null; here: string | null; others: string[] }

/** What a person wants to know about a hole: what is in it, and what it is connected with. */
export function aboutHole(plan: BreadboardPlan, key: string): HoleFacts {
  const [board, name] = key.split(':') as [string, string]
  const rail = name[0] === '+' || name[0] === '-'
  const on = plan.boards > 1 ? ` of board ${board}` : ''
  const number = name.slice(1)
  const row = name[0]! <= 'e' ? ['a', 'e'] : ['f', 'j']
  const near = sameStrip(key, plan.size)
  const used: { key: string; text: string; net: string | null }[] = [
    ...plan.parts.flatMap((p) => p.legs.map((l) => ({ key: holeKey(l.hole), text: `${p.ref}${l.pin ? `, pin ${l.pin}` : ''}`, net: l.net }))),
    ...plan.wires.flatMap((w) => [w.a, w.b].flatMap((e, n) => {
      if (!e.hole) return []
      const other = n ? w.a : w.b
      return [{ key: holeKey(e.hole), text: `${w.color} wire to ${other.hole ? shortName(other.hole) : `${other.ref}, pin ${other.pin}`}`, net: w.net }]
    })),
  ]
  const strip = used.filter((u) => near(u.key))
  return {
    name: rail ? `The ${name[0] === '+' ? 'plus' : 'minus'} rail beside row ${name[1]}${on}` : `Hole ${name}${on}`,
    strip: rail ? 'All holes of this rail are connected.' : `The holes ${row[0]}${number} to ${row[1]}${number} are connected.`,
    net: strip.find((u) => u.net)?.net ?? null,
    here: used.find((u) => u.key === key)?.text ?? null,
    others: strip.filter((u) => u.key !== key).map((u) => u.text),
  }
}

export const shortName = (h: HoleAt): string => (h.beside_row ? `the ${h.name[0] === '+' ? 'plus' : 'minus'} rail` : h.name)

/** The first step that isn't ticked, or the last one if all are. */
export const nextStep = (plan: BreadboardPlan, ticks: ReadonlySet<string>): number => {
  const n = plan.steps.findIndex((s) => !ticks.has(stepKey(s)))
  return n < 0 ? plan.steps.length - 1 : n
}
