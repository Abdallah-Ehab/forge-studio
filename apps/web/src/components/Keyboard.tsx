import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import type { Control, ControlValue } from '@/lib/bench'
import { belongsToPage, canBeChosen, choose, isKnob, keyName, Keys, mapOf, slotsOf, type Changes, type KeyMap, type Role, type Slot } from '@/lib/keyboard'

const place = (project: string) => `forge.keys.${project}`
function chosenIn(project: string): KeyMap {
  try { return (JSON.parse(localStorage.getItem(place(project)) ?? '{}') as KeyMap | null) ?? {} } catch { return {} }
}

/** While `on`, keys operate these controls. `each`: a short tap counts, although a slider usually keeps only its last place. */
export function useKeyboard({ project, controls, on, operate }: {
  project: string; controls: Control[]; on: boolean; operate: (id: string, value: ControlValue, each: boolean) => void
}) {
  const [chosen, setChosen] = useState(() => chosenIn(project))
  /** The slot that waits for its new key. */
  const [asking, setAsking] = useState<string | null>(null)
  const waits = useRef(false)
  waits.current = asking !== null
  const map = useMemo(() => mapOf(controls, chosen), [controls, chosen])
  const [keys] = useState(() => new Keys(controls, map))
  keys.controls = controls
  const send = useRef(operate)
  send.current = operate
  const does = useCallback((changes: Changes) => { for (const [id, value] of changes) send.current(id, value, !isKnob({ id })) }, [])
  /** Lets go of everything, as if all keys went up. */
  const letGo = useCallback(() => does(keys.releaseAll()), [keys, does])
  useEffect(() => { letGo(); keys.map = map }, [JSON.stringify(map)]) // eslint-disable-line

  useEffect(() => {
    if (!on) { setAsking(null); return }
    let tabbed = false
    const down = (e: KeyboardEvent) => {
      if (e.key === 'Tab') tabbed = true
      if (waits.current || belongsToPage(e, tabbed, !!document.querySelector('dialog[open]')) || !keys.has(e.code)) return
      e.preventDefault() // the page doesn't scroll, and a button that was clicked before isn't clicked again
      e.stopPropagation()
      does(keys.press(e.code, e.repeat))
    }
    const up = (e: KeyboardEvent) => {
      const changes = keys.release(e.code)
      if (!changes.length) return
      e.preventDefault()
      does(changes)
    }
    const mouse = () => { tabbed = false }
    const hidden = () => { if (document.hidden) letGo() }
    window.addEventListener('keydown', down, true)
    window.addEventListener('keyup', up, true)
    window.addEventListener('pointerdown', mouse, true)
    window.addEventListener('blur', letGo)
    document.addEventListener('visibilitychange', hidden)
    return () => {
      window.removeEventListener('keydown', down, true)
      window.removeEventListener('keyup', up, true)
      window.removeEventListener('pointerdown', mouse, true)
      window.removeEventListener('blur', letGo)
      document.removeEventListener('visibilitychange', hidden)
      letGo()
    }
  }, [on, keys, does, letGo])

  const set = (slot: string, key: string | null) => {
    const next = choose(chosen, slot, key)
    setChosen(next)
    setAsking(null)
    try { localStorage.setItem(place(project), JSON.stringify(next)) } catch { /* then it lasts until the page is closed */ }
  }
  const slots = slotsOf(controls)
  /** The keys of a control, to show beside its name. */
  const chips = (c: Control): ReactNode => {
    const own = slots.filter((s) => s.control === c.id)
    return on && own.length ? <span className="ml-auto flex gap-1">{own.map((s) => <Chip key={s.id} c={c} slot={s} code={map[s.id] ?? null} asking={asking === s.id} ask={(yes) => { letGo(); setAsking(yes ? s.id : null) }} set={(k) => set(s.id, k)} />)}</span> : null
  }
  return { chips, letGo, any: on && slots.some((s) => map[s.id]) }
}

const DOES: Record<Role, string> = { less: 'down', more: 'up', press: 'pressed' }

function Chip({ c, slot, code, asking, ask, set }: { c: Control; slot: Slot; code: string | null; asking: boolean; ask: (yes: boolean) => void; set: (key: string | null) => void }) {
  const label = `Key for ${c.ref} ${c.label}, ${DOES[slot.role]}`
  return (
    <button type="button" className={`min-w-6 rounded border px-1.5 text-center font-read text-xs ${asking ? 'border-beam text-ink' : 'border-edge2 text-soft hover:text-ink'}`} aria-label={`${label}: ${code ? keyName(code) : 'none'}`}
      title={asking ? 'Press the new key. Delete takes the key away, and Escape changes nothing.' : `${label}. Click to change it.`} onClick={() => ask(!asking)} onBlur={() => { if (asking) ask(false) }}
      onKeyDownCapture={(e) => {
        if (!asking || e.key === 'Tab') return
        e.preventDefault()
        e.stopPropagation()
        if (e.key === 'Escape') ask(false)
        else if (e.key === 'Delete' || e.key === 'Backspace') set(null)
        else if (canBeChosen(e.code)) set(e.code)
      }}>{asking ? 'Press a key' : code ? keyName(code) : '–'}</button>
  )
}
