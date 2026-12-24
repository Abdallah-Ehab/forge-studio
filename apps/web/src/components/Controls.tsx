import { useEffect, useRef, type ReactNode } from 'react'
import type { Control, ControlValue, PinSetting } from '@/lib/bench'
import { prettyUnit, sig } from '@/lib/units'
import { Segmented } from './ui'

const CODE_ONLY = ', which only code notices'

/** A switch, knob, keypad or pin that the user can operate. */
export function ControlRow({ c, set, keys }: { c: Control; set: (v: ControlValue) => void; /** The keys that operate it. */ keys?: ReactNode }) {
  const name = `${c.ref} ${c.label}`
  if (c.kind === 'pin') {
    const pin = c.value as PinSetting
    return (
      <div className="grid gap-1.5 text-sm">
        <span><b className="font-semibold">{c.ref}</b> <span className="text-soft">{c.label}</span></span>
        <Segmented label={name} value={pin.level} onChange={(level) => set({ ...pin, level })}
          options={[{ value: 'off', label: 'Input' }, { value: 'pullup', label: 'Pull-up' }, { value: 'low', label: 'Low' }, { value: 'high', label: 'High' }, { value: 'pwm', label: 'PWM' }]} small />
        {pin.level === 'pwm' && <Slider label={`${name} duty`} value={pin.duty * 100} min={1} max={99} unit="%" onChange={(v) => set({ ...pin, duty: v / 100 })} />}
      </div>
    )
  }
  if (c.kind === 'slider') {
    return (
      <div className="grid gap-1 text-sm">
        <span className="flex flex-wrap items-baseline gap-x-1"><b className="font-semibold">{c.ref}</b> <span className="text-soft">{c.label}{c.reading && CODE_ONLY}</span>{keys}</span>
        <Slider label={name} value={c.value as number} min={c.minimum ?? 0} max={c.maximum ?? 1} unit={c.unit} step={c.step} logarithmic={c.logarithmic} onChange={set} />
      </div>
    )
  }
  if (c.kind === 'keys') {
    return (
      <div className="grid gap-1.5 text-sm">
        <span className="flex flex-wrap items-baseline gap-x-1"><b className="font-semibold">{c.ref}</b> <span className="text-soft">{c.label}{c.reading && CODE_ONLY}</span>{keys}</span>
        <div role="group" aria-label={name} className="grid grid-cols-4 gap-1">
          {c.keys?.map((key) => <Hold key={key} label={`${c.ref} ${key}`} text={key} lit={c.value === key} set={(on) => set(on ? key : '')} />)}
        </div>
      </div>
    )
  }
  const on = c.value === true
  return (
    <div className="grid gap-1.5 text-sm">
      <span className="flex flex-wrap items-baseline gap-x-1"><b className="font-semibold">{c.ref}</b> <span className="text-soft">{c.label}{c.reading && CODE_ONLY}</span>{keys}</span>
      <div className="flex gap-2">
        <button role="switch" aria-checked={on} aria-label={name} className={`btn flex-1 ${on ? 'btn-on' : ''}`} onClick={() => set(!on)}>{c.names?.[on ? 1 : 0] ?? (on ? 'On' : 'Off')}</button>
        {c.kind === 'button' && <Hold label={name} set={set} />}
      </div>
    </div>
  )
}

/** Pressed only while the mouse or key is down, like a real push button. */
function Hold({ label, text = 'Hold', lit = false, set }: { label: string; text?: string; lit?: boolean; set: (v: boolean) => void }) {
  const down = useRef(false)
  const press = () => { if (!down.current) { down.current = true; set(true) } }
  const release = () => { if (down.current) { down.current = false; set(false) } }
  const last = useRef(release)
  last.current = release
  useEffect(() => () => last.current(), [])
  return (
    <button className={`btn touch-none justify-center px-1 select-none ${lit ? 'btn-on' : ''}`} aria-label={`Hold ${label}`} title="Pressed only while you hold it"
      onPointerDown={(e) => { e.currentTarget.setPointerCapture(e.pointerId); press() }} onPointerUp={release} onPointerCancel={release} onBlur={release}
      onKeyDown={(e) => { if (e.key === ' ' || e.key === 'Enter') { e.preventDefault(); press() } }}
      onKeyUp={(e) => { if (e.key === ' ' || e.key === 'Enter') release() }}>{text}</button>
  )
}

function Slider({ label, value, min, max, unit, step, logarithmic, onChange }: { label: string; value: number; min: number; max: number; unit: string; step?: number | null; logarithmic?: boolean; onChange: (v: number) => void }) {
  // Light goes from 0.1 to 20 000 lux: on a logarithmic scale, each step is a share and not an amount.
  const [to, from] = logarithmic ? [Math.log, Math.exp] : [(v: number) => v, (v: number) => v]
  const [low, high] = [to(min), to(max)]
  return (
    <div className="flex items-center gap-2">
      <input type="range" aria-label={label} aria-valuetext={`${sig(value, 3)} ${unit}`} className="min-w-0 flex-1 accent-beam" min={low} max={high} step={step ?? (high - low) / 200} value={to(Math.max(min, value))} onChange={(e) => onChange(Math.min(max, Math.max(min, from(Number(e.target.value)))))} />
      <span className="w-20 text-right font-read text-xs whitespace-nowrap">{step ? value : sig(value, 3)} {unit === '%' ? '%' : prettyUnit(unit)}</span>
    </div>
  )
}
