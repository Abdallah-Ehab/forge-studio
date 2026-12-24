import { stepKey, type BreadboardPlan } from '@/lib/breadboard'

/** All steps with a box to tick. Pointing at one or moving the keyboard focus to it lights up its holes. */
export function BreadboardSteps({ plan, ticks, toggle, lit, onLook }: {
  plan: BreadboardPlan; ticks: ReadonlySet<string>; toggle: (key: string) => void; lit: number | null; onLook: (step: number | null) => void
}) {
  return (
    <ol className="space-y-1" onMouseLeave={() => onLook(null)}>
      {plan.steps.map((s, n) => {
        const key = stepKey(s)
        const done = ticks.has(key)
        return (
          <li key={key} data-testid="breadboard-step" data-lit={n === lit} className={`rounded border px-2.5 py-1.5 ${n === lit ? 'border-live bg-raised' : 'border-transparent'}`} onMouseEnter={() => onLook(n)} onFocus={() => onLook(n)}>
            <label className={`flex items-start gap-2.5 ${done ? 'text-dim' : ''}`}>
              <input type="checkbox" className="mt-1" aria-label={`Step ${n + 1}: ${s.title}`} checked={done} onChange={() => toggle(key)} />
              <span className="min-w-0 flex-1"><b className="flex items-center gap-1.5 font-semibold">{n + 1}. {s.wire !== null && <span className="size-3 shrink-0 rounded-full border border-soft" style={{ background: plan.wires[s.wire]!.color }} />}{s.title}</b>
                {s.text.map((t) => <span key={t} className={`block ${done ? '' : 'text-soft'}`}>{t}</span>)}</span>
            </label>
          </li>
        )
      })}
    </ol>
  )
}
