import { useEffect, useRef, useState } from 'react'
import { errorText } from '@/lib/api'
import { toPart, type Pointer } from '@/lib/spot'
import { api, useStudio } from '@/state/studio'
import { drillAgain, remember, type Call } from '@/state/undo'
import type { Spot } from '@/types/forge'
import { Icon } from './ui'

const number = (text: string): number | null => { const n = Number(text.trim().replace(',', '.')); return text.trim() && Number.isFinite(n) && n > 0 ? n : null }
const capital = (s: string): string => s.charAt(0).toUpperCase() + s.slice(1)

/** Ask the agent about the place that the user clicked. */
export function SpotCard({ at, canDrill = false, onClose }: { at: Pointer; canDrill?: boolean; onClose: (sent: boolean) => void }) {
  const [screw, setScrew] = useState('M3')
  const [hole, setHole] = useState({ wide: '4', deep: '' })
  const [words, setWords] = useState({ text: '', size: '8', deep: '0.8', raised: false, turn: '0' })
  const projectId = useStudio((s) => s.projectId)
  const agent = useStudio((s) => s.live.agent)
  const version = useStudio((s) => s.live.partVersion[at.partId])
  const [spot, setSpot] = useState<Spot | null>(null)
  const [text, setText] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const changing = useRef(false)
  const where = { part_id: at.partId, instance_id: at.instanceId, point: toPart(at.point) }
  useEffect(() => {
    if (!projectId || changing.current) return // this very change may take away the surface here
    let stale = false
    setSpot(null)
    setError(null)
    api.callTool(projectId, 'cad_describe_point', where).then(
      (r) => { if (!stale) setSpot((r as { spot: Spot }).spot) },
      (e: unknown) => { if (!stale) setError(errorText(e, 'Forge couldn’t measure this place.')) },
    )
    return () => { stale = true }
  }, [projectId, at, version]) // eslint-disable-line
  const send = async () => {
    if (!projectId || !text.trim() || busy || !spot) return
    setBusy(true)
    setError(null)
    try { await api.sendMessage(projectId, text.trim(), where); onClose(true) }
    catch (e) { setBusy(false); setError(errorText(e, 'The message wasn’t sent.')) }
  }
  const change = async (tool: string, args: object, label: string, back: (out: never) => Call | Call[] | null, part = true) => {
    setBusy(true)
    changing.current = true
    setError(null)
    try {
      const undoing = tool === 'cad_fill_hole' ? back(undefined as never) : null // the hole is gone afterwards
      const all = { ...(part ? { part_id: at.partId } : {}), ...args }
      const out = (await api.callTool(projectId!, tool, all)) as { hole_id?: string; fastening?: { id: string } }
      const way = undoing ?? back(out as never)
      if (way) remember(label, (Array.isArray(way[0]) ? way : [way]) as Call[], [[tool, all]], out.fastening?.id ?? out.hole_id)
      onClose(true)
    }
    catch (e) { changing.current = false; setBusy(false); setError(errorText(e, 'The part wasn’t changed.')) }
  }
  const [wide, deep] = [number(hole.wide), number(hole.deep)]
  const [size, into] = [number(words.size), number(words.deep)]
  const write = () => change('cad_write_on_part', { instance_id: at.instanceId, point: where.point, text: words.text.trim(), size: { value: size, unit: 'mm' }, depth: { value: into, unit: 'mm' }, raised: words.raised, turn: { value: Number(words.turn), unit: 'deg' } }, 'Write on a part',
    (o: { letters_instance: string }) => [['cad_take_apart', { instance_id: at.instanceId, second: o.letters_instance }], ['assembly_remove', { kind: 'instance', id: o.letters_instance }]], false)
  return (
    <form aria-label="Ask about this place" data-testid="spot-card" className="absolute right-3 bottom-3 z-10 w-80 rounded border-2 border-beam bg-panel px-3 py-2.5 text-sm"
      onSubmit={(e) => { e.preventDefault(); void send() }} onKeyDown={(e) => { if (e.key === 'Escape') onClose(false) }}>
      <p className="font-semibold">{spot?.part_name ?? 'This place'}</p>
      <p className="text-soft" role="status">{spot ? `${capital(spot.description)}.` : error ? '' : 'Measuring…'}</p>
      <textarea key={at.point.toArray().join()} autoFocus aria-label="What should change here?" rows={3} className="field mt-2 resize-none" value={text}
        placeholder="What should change here?" onChange={(e) => setText(e.target.value)}
        onKeyDown={(e) => { if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); void send() } }} />
      {canDrill && spot?.kind === 'flat' && (
        <div className="mt-2 border-t border-edge pt-2"><p className="font-semibold">Or drill a hole here</p>
          <div className="mt-1 flex items-end gap-2"><label className="text-soft">Wide (mm)<input className="field mt-0.5 font-read text-ink" inputMode="decimal" value={hole.wide} onChange={(e) => setHole({ ...hole, wide: e.target.value })} /></label>
            <label className="text-soft">Deep (mm)<input className="field mt-0.5 font-read text-ink" inputMode="decimal" placeholder="through" value={hole.deep} onChange={(e) => setHole({ ...hole, deep: e.target.value })} /></label>
            <button type="button" className="btn" disabled={busy || !wide || (!!hole.deep.trim() && !deep)} onClick={() => void change('cad_drill_hole', { point: where.point, diameter: { value: wide, unit: 'mm' }, ...(deep ? { depth: { value: deep, unit: 'mm' } } : {}) }, 'Drill a hole', (o: { hole_id: string }) => ['cad_fill_hole', { part_id: at.partId, hole_id: o.hole_id }])}>Drill</button></div>
          {at.instanceId && <div className="mt-2 flex items-center gap-2"><label className="flex items-center gap-2 text-soft">Or a screw <select className="field w-auto" aria-label="Size of the screw" value={screw} onChange={(e) => setScrew(e.target.value)}>{['M2', 'M2.5', 'M3', 'M4', 'M5', 'M6'].map((s) => <option key={s}>{s}</option>)}</select></label>
            <button type="button" className="btn" disabled={busy} title="Into the part underneath. Forge finds a length that fits" onClick={() => void change('fasten_screw_here', { instance_id: at.instanceId, point: where.point, size: screw }, 'Put in a screw', (o: { fastening: { id: string } }) => ['fasten_remove', { id: o.fastening.id }], false)}>{busy ? 'Trying lengths…' : 'Screw it on'}</button></div>}
        </div>
      )}
      {canDrill && at.instanceId && spot?.kind === 'flat' && (
        <div className="mt-2 border-t border-edge pt-2"><label className="font-semibold">Or write something here<input className="field mt-0.5 font-normal" maxLength={60} value={words.text} onChange={(e) => setWords({ ...words, text: e.target.value })} onKeyDown={(e) => { if (e.key === 'Enter') { e.preventDefault(); if (words.text.trim() && size && into && !busy) void write() } }} /></label>
          {words.text.trim() && <>
            <div className="mt-1.5 grid grid-cols-3 gap-2"><label className="text-soft">Size (mm)<input className="field mt-0.5 font-read text-ink" inputMode="decimal" value={words.size} onChange={(e) => setWords({ ...words, size: e.target.value })} /></label>
              <label className="text-soft">{words.raised ? 'High (mm)' : 'Deep (mm)'}<input className="field mt-0.5 font-read text-ink" inputMode="decimal" value={words.deep} onChange={(e) => setWords({ ...words, deep: e.target.value })} /></label>
              <label className="text-soft">Turned<select className="field mt-0.5 text-ink" aria-label="Turned" value={words.turn} onChange={(e) => setWords({ ...words, turn: e.target.value })}>{['0', '90', '180', '270'].map((d) => <option key={d} value={d}>{d}°</option>)}</select></label></div>
            <div className="mt-1.5 flex items-center gap-2"><label className="flex flex-1 items-center gap-2 text-soft"><input type="checkbox" className="accent-beam" checked={words.raised} onChange={(e) => setWords({ ...words, raised: e.target.checked })} />Let it stand out</label>
              <button type="button" className="btn" disabled={busy || !size || !into} onClick={() => void write()}>{busy ? 'Working…' : 'Write'}</button></div>
          </>}
        </div>
      )}
      {canDrill && spot?.joint?.startsWith('by-hand-') && <button type="button" className="btn mt-2" disabled={busy} onClick={() => void change('cad_fill_hole', { hole_id: spot.joint }, 'Fill the hole', () => { const p = useStudio.getState().live.parts[at.partId]; return p ? drillAgain(p, spot.joint!) : null })}>Fill this hole again</button>}
      {error && <p role="alert" className="mt-1.5 text-bad">{error}</p>}
      {agent !== 'running' && agent !== 'idle' && <p className="mt-1.5 text-soft">Your agent sees this when it reads its messages. Tell it: “Read my messages in Forge.”</p>}
      <div className="mt-2 flex gap-2">
        <button className="btn btn-main" disabled={busy || !spot || !text.trim()}><Icon name="send" />Send</button>
        <button type="button" className="btn" onClick={() => onClose(false)}>Cancel</button>
      </div>
    </form>
  )
}
