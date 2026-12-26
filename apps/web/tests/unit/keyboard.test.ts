import { expect, it } from 'vitest'
import type { Control } from '@/lib/bench'
import { belongsToPage, canBeChosen, choose, guess, keyName, Keys, mapOf } from '@/lib/keyboard'

const control = (id: string, kind: Control['kind'], value: Control['value'], more = {}): Control => ({
  id, ref: id.split('.')[0]!, label: '', kind, value, minimum: kind === 'slider' ? 0 : null, maximum: kind === 'slider' ? 1 : null, unit: '', names: null, reading: false, ...more,
})
const volts = control('BT1.output_voltage', 'slider', 6, { maximum: 12 })
const far = control('U4.distance', 'slider', 50, { reading: true })
const [x, y, stick] = [control('U3.x', 'slider', 0.5), control('U3.y', 'slider', 0.5), control('U3.pressed', 'button', false)]
const knob = control('RV1.position', 'slider', 0.3)
const lamp = control('SW1.active', 'switch', false)
const all = [volts, knob, x, y, stick, far, lamp]

it('gives a joystick the arrow keys, a knob WASD, and buttons numbers', () => {
  expect(guess(all)).toEqual({
    'U3.x:less': 'ArrowLeft', 'U3.x:more': 'ArrowRight', 'U3.y:less': 'ArrowDown', 'U3.y:more': 'ArrowUp',
    'RV1.position:less': 'KeyA', 'RV1.position:more': 'KeyD', 'U3.pressed:press': 'Digit1', 'SW1.active:press': 'Digit2',
  })
  // Two knobs steer like one stick.
  expect(guess([knob, control('RV2.position', 'slider', 0)])).toMatchObject({ 'RV1.position:less': 'ArrowLeft', 'RV2.position:more': 'ArrowUp' })
})

it('springs back when the key goes up', () => {
  const keys = new Keys(all, guess(all))
  expect(keys.press('ArrowUp')).toEqual([['U3.y', 1]])
  expect(keys.press('ArrowUp')).toEqual([]) // the keyboard repeats it
  expect(keys.press('ArrowRight')).toEqual([['U3.x', 1]])
  expect(keys.press('ArrowDown')).toEqual([['U3.y', 0.5]]) // both ways at once is no way
  expect(keys.release('ArrowUp')).toEqual([['U3.y', 0]])
  expect(keys.release('ArrowDown')).toEqual([['U3.y', 0.5]])
  expect(keys.press('ArrowUp', true)).toEqual([]) // it isn't down any more, as after the window lost focus
  const at = (changes: ReturnType<Keys['press']>) => changes.map(([id, v]) => [id, Math.round(Number(v) * 100) / 100])
  expect(at(keys.press('KeyD'))).toEqual([['RV1.position', 0.35]]) // a knob goes on by steps
  expect(at(keys.press('KeyD', true))).toEqual([['RV1.position', 0.4]]) // the circuit hasn't answered yet
  keys.controls = all.map((c) => (c === knob ? { ...c, value: 0.4 } : c))
  expect(keys.release('KeyD')).toEqual([]) // and stays there
  expect(at(keys.press('KeyA'))).toEqual([['RV1.position', 0.35]])
  for (let n = 0; n < 9; n++) keys.press('KeyA', true)
  expect(keys.press('KeyA', true)).toEqual([['RV1.position', 0]])
  keys.release('KeyA')
  expect(keys.press('KeyQ')).toEqual([])
  expect(keys.has('KeyQ')).toBe(false)
})

it('holds a button, turns a switch over, and lets go of everything', () => {
  const keys = new Keys(all, guess(all))
  expect([keys.press('Digit1'), keys.release('Digit1')]).toEqual([[['U3.pressed', true]], [['U3.pressed', false]]])
  expect([keys.press('Digit2'), keys.release('Digit2')]).toEqual([[['SW1.active', true]], []])
  for (const code of ['ArrowUp', 'ArrowLeft', 'ArrowRight', 'Digit1']) keys.press(code)
  expect(keys.releaseAll()).toEqual([['U3.y', 0.5], ['U3.x', 0.5], ['U3.pressed', false]])
  expect(keys.releaseAll()).toEqual([])
  expect(keys.release('ArrowUp')).toEqual([])
})

it('keeps what a person chose, and gives a key only one thing to do', () => {
  let chosen = choose({}, 'U3.y:more', 'KeyA')
  expect(mapOf(all, chosen)).toMatchObject({ 'U3.y:more': 'KeyA', 'RV1.position:less': null, 'U3.y:less': 'ArrowDown' })
  chosen = choose(chosen, 'U3.pressed:press', 'KeyA')
  expect(mapOf(all, chosen)).toMatchObject({ 'U3.pressed:press': 'KeyA', 'U3.y:more': 'ArrowUp' })
  chosen = choose(chosen, 'U3.pressed:press', null)
  expect(mapOf(all, chosen)).toMatchObject({ 'U3.pressed:press': null, 'RV1.position:less': 'KeyA' })
  expect(mapOf(all, { 'gone.x:less': 'ArrowUp' })['U3.y:more']).toBe('ArrowUp') // that part isn't there any more
  expect([keyName('KeyW'), keyName('Digit1'), keyName('ArrowUp'), keyName('Numpad8')]).toEqual(['W', '1', '↑', 'Num 8'])
  expect([canBeChosen('Space'), canBeChosen('F5'), canBeChosen('Tab'), canBeChosen('Escape')]).toEqual([true, false, false, false])
})

it('leaves keys to fields, shortcuts and dialogs', () => {
  const at = (matches: string[]) => ({ closest: (list: string) => (matches.some((m) => list.includes(m)) ? {} : null) }) as unknown as EventTarget
  const key = (code: string, target: EventTarget | null = null, more = {}) => ({ code, target, ctrlKey: false, metaKey: false, altKey: false, ...more })
  expect(belongsToPage(key('KeyW'), false, false)).toBe(false)
  expect(belongsToPage(key('KeyW', at(['textarea'])), false, false)).toBe(true)
  expect(belongsToPage(key('KeyW', at(['contenteditable'])), false, false)).toBe(true)
  expect(belongsToPage(key('KeyS', null, { ctrlKey: true }), false, false)).toBe(true)
  expect(belongsToPage(key('KeyW'), false, true)).toBe(true)
  // Whoever moves through the page with Tab still presses buttons with Space.
  expect(belongsToPage(key('Space', at(['summary'])), true, false)).toBe(true)
  expect(belongsToPage(key('Space', at(['summary'])), false, false)).toBe(false)
  expect(belongsToPage(key('KeyW', at(['summary'])), true, false)).toBe(false)
})

it('flies with two sticks: the throttle stays, and the rest springs back', () => {
  const stick = (name: string, value: number, low = -100) => control(`U4.${name}`, 'slider', value, { minimum: low, maximum: 100, reading: true })
  const remote = [stick('roll', 0), stick('pitch', 0), stick('throttle', 20, 0), stick('yaw', 0), stick('switch_a', 0, 0), stick('knob', 0, 0)]
  const keys = new Keys(remote, guess(remote))
  expect([keys.press('ArrowUp'), keys.release('ArrowUp')]).toEqual([[['U4.pitch', 100]], [['U4.pitch', 0]]])
  expect([keys.press('KeyA'), keys.release('KeyA')]).toEqual([[['U4.yaw', -100]], [['U4.yaw', 0]]])
  expect([keys.press('KeyW'), keys.release('KeyW')]).toEqual([[['U4.throttle', 25]], []])
  expect([keys.press('Digit1'), keys.release('Digit1')]).toEqual([[['U4.switch_a', 100]], []])
  keys.controls = remote.map((c) => (c.id === 'U4.switch_a' ? { ...c, value: 100 } : c))
  expect(keys.press('Digit1')).toEqual([['U4.switch_a', 0]])
})
