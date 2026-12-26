import { useFrame, useThree } from '@react-three/fiber'
import { useEffect, useMemo, useRef, useState } from 'react'
import { DoubleSide, type BufferAttribute } from 'three'
import { errorText } from '@/lib/api'
import { clamp01, easeOut, useEffects } from '@/lib/effects'
import type { Pointer } from '@/lib/spot'
import { drop, exaggeration, newtons, readResult, stops, strengthGeometry, testInput, WAYS, type Held, type Pushed, type StrengthResult, type Way } from '@/lib/strength'
import { sig } from '@/lib/units'
import { api, useStudio } from '@/state/studio'
import { Icon } from './ui'

export interface Shown { runId: string; instanceId: string; result: StrengthResult }

/** The part in the colours of its load, bending and springing back once, and then staying bent. */
export function BentPart({ result, bend }: { result: StrengthResult; bend: number }) {
  const { geometry, rest, move } = useMemo(() => strengthGeometry(result), [result])
  const invalidate = useThree((s) => s.invalidate)
  const effects = useEffects()
  const start = useRef<number | null>(null)
  const drawn = useRef(NaN)
  useEffect(() => { start.current = null; invalidate(); return () => geometry.dispose() }, [geometry, invalidate])
  useEffect(() => { invalidate() }, [bend, invalidate])
  useFrame(() => {
    start.current ??= performance.now()
    const age = effects === 'full' ? clamp01((performance.now() - start.current) / 1200) : 1
    const now = bend * easeOut(age)
    if (now !== drawn.current) {
      drawn.current = now
      const at = geometry.getAttribute('position') as BufferAttribute
      const to = at.array as Float32Array
      for (let i = 0; i < to.length; i++) to[i] = rest[i]! + move[i]! * now
      at.needsUpdate = true
      geometry.computeBoundingSphere()
    }
    if (age < 1) invalidate()
  })
  return <mesh geometry={geometry}><meshStandardMaterial vertexColors side={DoubleSide} flatShading roughness={0.7} metalness={0} /></mesh>
}

export type Next = 'held' | 'push'
export interface Setup { held: Held[]; pushes: Pushed[]; next: Next }
export const emptySetup: Setup = { held: [], pushes: [], next: 'held' }

/** A click on the part adds a place. Another part starts again, because one part is tested at a time. */
export function addPlace(s: Setup, at: Pointer): Setup {
  const part = (s.held[0] ?? s.pushes[0])?.at
  const same = !part || (part.partId === at.partId && part.instanceId === at.instanceId)
  const from = same ? s : emptySetup
  return from.next === 'held' ? { ...from, held: [...from.held, { at, around: false }] }
    : { ...from, pushes: [...from.pushes, { at, around: false, amount: '10', unit: 'N', way: 'into' }] }
}

export function StrengthPanel({ setup, onSetup, shown, onShown, bend, onBend, onClose }: {
  setup: Setup; onSetup: (s: Setup) => void; shown: Shown | null; onShown: (s: Shown | null) => void; bend: number; onBend: (v: number) => void; onClose: () => void
}) {
  const projectId = useStudio((s) => s.projectId)
  const at = (setup.held[0] ?? setup.pushes[0])?.at
  const name = useStudio((s) => s.live.parts[shown?.result.part_id ?? at?.partId ?? '']?.name)
  const run = useStudio((s) => (shown ? s.live.runs[shown.runId]?.run : undefined))
  const [safety, setSafety] = useState('2')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const factor = Number(safety.replace(',', '.'))
  const input = at && factor >= 1 && factor <= 20 ? testInput(at.partId, setup.held, setup.pushes, factor) : null
  const change = <K extends 'held' | 'pushes'>(kind: K, n: number, patch: Partial<Setup[K][number]> | null) =>
    onSetup({ ...setup, [kind]: patch ? setup[kind].map((x, i) => (i === n ? { ...x, ...patch } : x)) : setup[kind].filter((_, i) => i !== n) })
  const test = async () => {
    if (!projectId || !input || !at) return
    setBusy(true)
    setError(null)
    try {
      const out = (await api.callTool(projectId, 'cad_test_strength', input)) as { view: string; run: { id: string } }
      onShown({ runId: out.run.id, instanceId: at.instanceId ?? at.partId, result: readResult(await api.file(projectId, out.view)) })
    } catch (e) { setError(errorText(e, 'The part couldn’t be tested.')) }
    setBusy(false)
  }
  return (
    <section aria-label="Strength test" className="flex w-80 shrink-0 flex-col overflow-y-auto border-l border-edge bg-panel px-3 py-2.5 text-sm">
      <div className="flex items-center"><h2 className="text-base font-semibold">{name ? `Strength of ${name}` : 'Test the strength of a part'}</h2>
        <button className="btn ml-auto" aria-label="Close the strength test" onClick={onClose}><Icon name="cross" /></button></div>
      {shown ? <Result shown={shown} bend={bend} onBend={onBend} assumptions={run?.assumptions ?? []} onBack={at ? () => onShown(null) : null} /> : (
        <>
          <Places title="1. Where is it held?" hint="Click the screw holes, or the side that lies on something." on={setup.next === 'held'} onPick={() => onSetup({ ...setup, next: 'held' })} count={setup.held.length}>
            {setup.held.map((h, n) => (
              <li key={n} className="border-t border-edge py-1.5"><div className="flex items-center gap-2">Held {n + 1}<Remove label={`Remove held ${n + 1}`} onClick={() => change('held', n, null)} /></div>
                <Around on={h.around} label={`Held ${n + 1} only near the point`} onChange={(around) => change('held', n, { around })} /></li>
            ))}
          </Places>
          <Places title="2. What pushes on it?" hint="Click the place where something pushes or hangs." on={setup.next === 'push'} onPick={() => onSetup({ ...setup, next: 'push' })} count={setup.pushes.length}>
            {setup.pushes.map((p, n) => (
              <li key={n} className="border-t border-edge py-1.5">
                <div className="flex items-center gap-1.5">
                  <input aria-label={`Push ${n + 1}`} inputMode="decimal" className="field w-16 text-right font-read" value={p.amount} aria-invalid={newtons(p) === null} onChange={(e) => change('pushes', n, { amount: e.target.value })} />
                  <select aria-label={`Unit of push ${n + 1}`} className="field w-auto" value={p.unit} onChange={(e) => change('pushes', n, { unit: e.target.value as 'N' | 'kg' })}><option value="N">N</option><option value="kg">kg</option></select>
                  <Remove label={`Remove push ${n + 1}`} onClick={() => change('pushes', n, null)} />
                </div>
                <select aria-label={`Direction of push ${n + 1}`} className="field mt-1.5" value={p.way} onChange={(e) => change('pushes', n, { way: e.target.value as Way })}>
                  {Object.entries(WAYS).map(([id, label]) => <option key={id} value={id}>{label}</option>)}</select>
                <Around on={p.around} label={`Push ${n + 1} only near the point`} onChange={(around) => change('pushes', n, { around })} />
                {setup.pushes.length === 1 && <div className="mt-1 flex items-center gap-2 text-soft">
                  <label className="flex items-center gap-2"><input type="checkbox" checked={p.falls !== undefined} onChange={(e) => change('pushes', n, { falls: e.target.checked ? '10' : undefined })} />It falls onto the part</label>
                  {p.falls !== undefined && <label className="flex items-center gap-1">from <input aria-label="Height of the fall in cm" inputMode="decimal" className="field w-14 text-right font-read" value={p.falls} aria-invalid={drop(p.falls) === null} onChange={(e) => change('pushes', n, { falls: e.target.value })} /> cm</label>}
                </div>}
              </li>
            ))}
          </Places>
          <label className="mt-3 flex items-center gap-2">It must hold <input aria-label="Safety factor" inputMode="decimal" className="field w-14 text-right font-read" value={safety} onChange={(e) => setSafety(e.target.value)} /> times this load</label>
          <button className="btn btn-main mt-3" disabled={!input || busy} onClick={() => void test()}>{busy ? 'Bending the part…' : 'Test it'}</button>
          <p className="mt-1.5 text-soft">10 N is about the weight of 1 kg. Directions are those of the part as it was drawn.</p>
        </>
      )}
      {error && <p role="alert" className="mt-2 text-bad">{error}</p>}
    </section>
  )
}

function Places({ title, hint, on, onPick, count, children }: { title: string; hint: string; on: boolean; onPick: () => void; count: number; children: React.ReactNode }) {
  return (
    <div className="mt-3">
      <div className="flex items-center gap-2"><h3 className="font-semibold">{title}</h3>
        <button className={`btn ml-auto ${on ? 'btn-on' : ''}`} aria-pressed={on} aria-label={`Add: ${title}`} onClick={onPick}>{on ? 'Click the part' : count ? 'Add more' : 'Add'}</button></div>
      {(on || !count) && <p className="mt-0.5 text-soft">{hint}</p>}
      <ul className="mt-1">{children}</ul>
    </div>
  )
}
const Remove = ({ label, onClick }: { label: string; onClick: () => void }) => <button className="ml-auto text-soft underline underline-offset-3 hover:text-ink" aria-label={label} onClick={onClick}>Remove</button>
const Around = ({ on, label, onChange }: { on: boolean; label: string; onChange: (v: boolean) => void }) => (
  <label className="mt-1 flex items-center gap-2 text-soft"><input type="checkbox" aria-label={label} checked={on} onChange={(e) => onChange(e.target.checked)} />Only near this point, not the whole face</label>
)

function Result({ shown, bend, onBend, assumptions, onBack }: { shown: Shown; bend: number; onBend: (v: number) => void; assumptions: string[]; onBack: (() => void) | null }) {
  const r = shown.result
  const good = r.holds >= r.safety
  const most = exaggeration(r)
  const breaks = r.force * r.holds
  const load = r.blow ? 'blow' : 'load'
  const list = stops(r.safety)
  const end = list.at(-1)![0]
  return (
    <div data-testid="strength-result" data-holds={r.holds}>
      <p className={`mt-2 text-lg font-semibold ${good ? 'text-good' : 'text-bad'}`}>{r.holds >= 100 ? `Holds more than 100 times this ${load}` : r.holds >= 1 ? `Holds about ${sig(r.holds, 2)} times this ${load}` : `Breaks under this ${load}`}</p>
      <p>{good ? `You asked for ${r.safety} times.` : `You asked for ${r.safety} times, so it isn’t strong enough.`} It gives way at about {sig(breaks, 2)} N{r.blow ? '' : `, the weight of ${sig(breaks / 9.81, 2)} kg`}.</p>
      <p className="mt-1.5">{r.layers_part_first ? 'The printed layers come apart first, at the marked place.' : 'It gives way first at the marked place.'}</p>
      {r.blow && <p className="mt-1.5">When it hits, it pushes with about {sig(r.force, 2)} N for a moment, {sig(r.blow, 2)} times its weight.</p>}
      <p className="mt-1.5">It bends {sig(r.most_moved, 2)} mm.</p>
      <label className="mt-2 flex items-center gap-2 text-soft">Bend shown <input type="range" className="flex-1 accent-beam" min={0} max={most} step={most / 100} value={bend} onChange={(e) => onBend(Number(e.target.value))} /><span className="w-14 font-read text-xs">{sig(bend, 2)}×</span></label>
      <div className="mt-3 h-2.5 rounded" style={{ background: `linear-gradient(90deg, ${list.map(([v, c]) => `${c} ${(100 * v) / end}%`).join(', ')})` }} />
      <div className="flex justify-between text-xs text-soft"><span>no load</span><span>your limit</span><span>breaks</span></div>
      {r.advice.length > 0 && <ul className="mt-3 list-disc space-y-1 pl-4">{r.advice.map((a) => <li key={a}>{a}</li>)}</ul>}
      <details className="mt-3 text-soft"><summary>What this doesn’t tell you</summary><ul className="mt-1 list-disc space-y-1 pl-4">{assumptions.map((a) => <li key={a}>{a}</li>)}</ul></details>
      {onBack && <button className="btn mt-3" onClick={onBack}>Change the test</button>}
    </div>
  )
}
