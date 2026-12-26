// The keyboard of the computer operates the circuit while it runs live: which key does what, and what a key that goes down or up changes.
import type { Control, ControlValue } from './bench'

/** What a key can do. `less` and `more` hold a stick at its end for as long as the key is down, and turn a knob step by step. */
export type Role = 'less' | 'more' | 'press'
export interface Slot { id: string; control: string; role: Role }
/** Which key belongs to a slot, as the place of the key (`KeyW`), so that it works with every keyboard. Null for none. */
export type KeyMap = Record<string, string | null>
export type Changes = [control: string, value: ControlValue][]

const STICKS = [['ArrowLeft', 'ArrowRight', 'ArrowDown', 'ArrowUp'], ['KeyA', 'KeyD', 'KeyS', 'KeyW'], ['KeyJ', 'KeyL', 'KeyK', 'KeyI']] as const
const MOST_DIGITS = 9
/** Of a joystick, and the knob of a potentiometer. Voltages, loads and what sensors measure don't belong in the hand that steers. */
const nameOf = (c: Control) => c.id.slice(c.ref.length + 1)
/** Those of a remote control are readings, because its receiver tells them to the code and not to the circuit. */
const REMOTE = ['roll', 'pitch', 'yaw', 'throttle']
const isStick = (c: Control) => c.kind === 'slider' && (c.reading ? REMOTE : ['x', 'y', 'position']).includes(nameOf(c))
/** It stays where it is turned to, unlike a stick. */
export const isKnob = (c: Pick<Control, 'id'>) => /\.(position|throttle)$/.test(c.id)
/** A switch that only has two places, although it is told as a number. */
const isFlip = (c: Control) => c.kind === 'slider' && nameOf(c) === 'switch_a'
const KNOB_STEP = 0.05 // of its way
const isPress = (c: Control) => c.kind === 'button' || c.kind === 'switch' || isFlip(c)

export function slotsOf(controls: Control[]): Slot[] {
  const slot = (c: Control, role: Role): Slot => ({ id: `${c.id}:${role}`, control: c.id, role })
  return controls.flatMap((c) => (isStick(c) ? [slot(c, 'less'), slot(c, 'more')] : isPress(c) ? [slot(c, 'press')] : []))
}

/** A joystick, or two knobs, get the arrow keys, and the next ones WASD and IJKL. Buttons and switches get 1 to 9. */
export function guess(controls: Control[]): KeyMap {
  const out: KeyMap = Object.fromEntries(slotsOf(controls).map((s) => [s.id, null]))
  const sticks = controls.filter(isStick)
  const both = sticks.filter((c) => !isKnob(c))
  const ordered = [...both, ...sticks.filter((c) => !both.includes(c))]
  ordered.slice(0, STICKS.length * 2).forEach((c, n) => {
    const keys = STICKS[Math.floor(n / 2)]!
    out[`${c.id}:less`] = keys[(n % 2) * 2]!
    out[`${c.id}:more`] = keys[(n % 2) * 2 + 1]!
  })
  controls.filter(isPress).slice(0, MOST_DIGITS).forEach((c, n) => { out[`${c.id}:press`] = `Digit${n + 1}` })
  return out
}

/** The guess, with what the person has chosen instead. A key that they gave to something else is taken from what had it. */
export function mapOf(controls: Control[], chosen: KeyMap): KeyMap {
  const out = guess(controls)
  const own = Object.entries(chosen).filter(([id]) => id in out)
  const taken = new Set(own.map(([, key]) => key))
  for (const id of Object.keys(out)) if (taken.has(out[id]!)) out[id] = null
  return { ...out, ...Object.fromEntries(own) }
}

/** The choice of a person after they gave a slot a key, or none. */
export function choose(chosen: KeyMap, slot: string, key: string | null): KeyMap {
  const rest = Object.entries(chosen).filter(([, k]) => k === null || k !== key)
  return { ...Object.fromEntries(rest), [slot]: key }
}

const NAMES: Record<string, string> = { ArrowLeft: '←', ArrowRight: '→', ArrowUp: '↑', ArrowDown: '↓', Space: 'Space', Enter: 'Enter', Minus: '-', Equal: '=', Comma: ',', Period: '.', Slash: '/', Semicolon: ';', Quote: '\'', BracketLeft: '[', BracketRight: ']', Backslash: '\\', Backquote: '`' }
export const keyName = (code: string): string => NAMES[code] ?? code.replace(/^(Key|Digit)/, '').replace(/^Numpad/, 'Num ')
/** Keys that the page or the browser needs, so nobody can choose them. */
export const canBeChosen = (code: string): boolean => code in NAMES || /^(Key[A-Z]|Digit\d|Numpad\w+)$/.test(code)

/** The keys that are down, and what they do. It knows nothing of the page, which only passes on what happens. */
export class Keys {
  private readonly down = new Map<string, Slot>()
  /** Where the keys have turned a knob to. What the circuit says comes a little later. */
  private readonly turned = new Map<string, number>()

  constructor(public controls: Control[], public map: KeyMap) {}

  has(code: string): boolean { return this.slotFor(code) !== undefined }
  private slotFor(code: string): Slot | undefined { return slotsOf(this.controls).find((s) => this.map[s.id] === code) }

  /** `again`: the keyboard repeats a key that is held down, which only turns knobs on. */
  press(code: string, again = false): Changes {
    const slot = this.slotFor(code)
    const c = this.controls.find((x) => x.id === slot?.control)
    if (!slot || !c || this.down.has(code) !== again) return []
    if (isKnob(c)) {
      const [low, high] = [c.minimum ?? 0, c.maximum ?? 1]
      const from = (again ? this.turned.get(c.id) : undefined) ?? (c.value as number)
      const to = Math.min(high, Math.max(low, from + (slot.role === 'more' ? KNOB_STEP : -KNOB_STEP) * (high - low)))
      this.down.set(code, slot)
      this.turned.set(c.id, to)
      return [[c.id, to]]
    }
    if (again) return []
    if (slot.role === 'press') {
      this.down.set(code, slot)
      if (isFlip(c)) { const [low, high] = [c.minimum ?? 0, c.maximum ?? 1]; return [[c.id, (c.value as number) > (low + high) / 2 ? low : high]] }
      return [[c.id, c.kind === 'switch' ? c.value !== true : true]]
    }
    this.down.set(code, slot)
    return [[c.id, this.place(c)]]
  }

  release(code: string): Changes {
    const slot = this.down.get(code)
    this.down.delete(code)
    const c = this.controls.find((x) => x.id === slot?.control)
    if (!slot || !c || isKnob(c)) return []
    if (slot.role === 'press') return c.kind === 'button' ? [[c.id, false]] : [] // a switch stays where it is
    return [[c.id, this.place(c)]]
  }

  releaseAll(): Changes {
    // Only the last one of each slider counts, or it would jump to its other end on the way back.
    return [...new Map([...this.down.keys()].flatMap((code) => this.release(code)))]
  }

  private held(control: string): Slot[] { return [...this.down.values()].filter((s) => s.control === control) }
  private place(c: Control): number {
    const roles = new Set(this.held(c.id).map((s) => s.role))
    if (roles.size !== 1) return ((c.minimum ?? 0) + (c.maximum ?? 1)) / 2 // the stick springs back
    return roles.has('more') ? (c.maximum ?? 1) : (c.minimum ?? 0)
  }
}

const TYPED = 'textarea, select, [contenteditable=""], [contenteditable=true], input:not([type=range], [type=checkbox], [type=radio], [type=button])'
/** Whether a key belongs to the page and not to the circuit. `tabbed`: the person moves through the page with Tab. */
export function belongsToPage(e: Pick<KeyboardEvent, 'code' | 'ctrlKey' | 'metaKey' | 'altKey' | 'target'>, tabbed: boolean, dialogOpen: boolean): boolean {
  if (e.ctrlKey || e.metaKey || e.altKey || dialogOpen) return true
  const at = e.target as Partial<Element> | null
  if (!at?.closest) return false
  if (at.closest(TYPED)) return true
  return tabbed && /^(Arrow|Space|Enter)/.test(e.code) && !!at.closest('button, a, input, summary, [role=tab], [role=button], [role=separator], [tabindex="0"]')
}
