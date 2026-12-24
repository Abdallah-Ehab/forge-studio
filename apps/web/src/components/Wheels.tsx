import { useMemo, useState } from 'react'
import type { Floor } from '@/lib/floor'
import { humanize } from '@/lib/labels'
import { standOf } from '@/lib/wheels'
import type { Assembly, Part } from '@/types/forge'

/** Which joints are wheels and what else touches the floor. It begins with a guess, or with what the floor has now. */
export function WheelForm({ assembly, parts, floor, save, cancel }: {
  assembly: Assembly; parts: Record<string, Part>; floor: Floor | null
  /** Resolves to what went wrong, or null. */
  save: (floor: Floor | Pick<Floor, 'wheels' | 'rests'> | null) => Promise<string | null>
  cancel: () => void
}) {
  const stand = useMemo(() => standOf(assembly, parts), [assembly, parts])
  const [wheels, setWheels] = useState(() => floor?.wheels.map((w) => w.joint_id) ?? stand.wheels.filter((w) => w.likely).map((w) => w.joint))
  const [rests, setRests] = useState(() => floor?.rests ?? stand.rests.filter((r) => r.likely).map((r) => r.part))
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  // What the floor names already is always in the list, also if it wouldn't be guessed.
  const joints = [...new Set([...stand.wheels.map((w) => w.joint), ...wheels])]
  const others = [...new Set([...stand.rests.map((r) => r.part), ...rests])]
  const flip = (list: string[], x: string) => (list.includes(x) ? list.filter((y) => y !== x) : [...list, x])
  const send = async (next: Parameters<typeof save>[0]) => {
    setBusy(true)
    const problem = await save(next)
    setBusy(false)
    setError(problem)
    if (!problem) cancel()
  }
  const rows = (names: string[], list: string[], set: (l: string[]) => void) => names.map((x) => (
    <label key={x} className="flex items-center gap-2"><input type="checkbox" className="accent-beam" checked={list.includes(x)} onChange={() => set(flip(list, x))} />{humanize(x)}</label>
  ))
  return (
    <form aria-label="Wheels" className="mt-2 grid gap-2 rounded border border-edge2 p-2" onSubmit={(e) => {
      e.preventDefault()
      const old = new Map(floor?.wheels.map((w) => [w.joint_id, w]))
      void send({ ...floor, wheels: wheels.map((id) => old.get(id) ?? { joint_id: id, diameter: null, grip: null }), rests })
    }}>
      <fieldset className="grid gap-1"><legend className="text-soft">Which joints are wheels?</legend>{rows(joints, wheels, setWheels)}</fieldset>
      {!!others.length && <fieldset className="grid gap-1"><legend className="text-soft">What else touches the floor?</legend>{rows(others, rests, setRests)}</fieldset>}
      <p className="text-soft">It needs three places on the floor, such as two wheels and a ball.</p>
      {error && <p role="alert" className="text-bad">{error}</p>}
      <div className="flex flex-wrap gap-1.5">
        <button className="btn btn-main" disabled={!wheels.length || busy}>{floor ? 'Save' : 'Put it on the floor'}</button>
        <button type="button" className="btn" onClick={cancel}>Cancel</button>
        {floor && <button type="button" className="btn" disabled={busy} title="The track, boxes and walls are removed too" onClick={() => void send(null)}>Remove the floor</button>}
      </div>
    </form>
  )
}
