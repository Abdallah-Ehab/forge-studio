import { useEffect, useState } from 'react'
import { errorText } from '@/lib/api'
import { toPart, type Pointer } from '@/lib/spot'
import { api, useStudio } from '@/state/studio'
import type { Spot } from '@/types/forge'
import { Icon } from './ui'

const capital = (s: string): string => s.charAt(0).toUpperCase() + s.slice(1)

/** Ask the agent about the place that the user clicked. */
export function SpotCard({ at, onClose }: { at: Pointer; onClose: (sent: boolean) => void }) {
  const projectId = useStudio((s) => s.projectId)
  const agent = useStudio((s) => s.live.agent)
  const version = useStudio((s) => s.live.partVersion[at.partId])
  const [spot, setSpot] = useState<Spot | null>(null)
  const [text, setText] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const where = { part_id: at.partId, instance_id: at.instanceId, point: toPart(at.point) }
  useEffect(() => {
    if (!projectId) return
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
  return (
    <form aria-label="Ask about this place" data-testid="spot-card" className="absolute right-3 bottom-3 z-10 w-80 rounded border-2 border-beam bg-panel px-3 py-2.5 text-sm"
      onSubmit={(e) => { e.preventDefault(); void send() }} onKeyDown={(e) => { if (e.key === 'Escape') onClose(false) }}>
      <p className="font-semibold">{spot?.part_name ?? 'This place'}</p>
      <p className="text-soft" role="status">{spot ? `${capital(spot.description)}.` : error ? '' : 'Measuring…'}</p>
      <textarea key={at.point.toArray().join()} autoFocus aria-label="What should change here?" rows={3} className="field mt-2 resize-none" value={text}
        placeholder="What should change here?" onChange={(e) => setText(e.target.value)}
        onKeyDown={(e) => { if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); void send() } }} />
      {error && <p role="alert" className="mt-1.5 text-bad">{error}</p>}
      {agent !== 'running' && agent !== 'idle' && <p className="mt-1.5 text-soft">Your agent sees this when it reads its messages. Tell it: “Read my messages in Forge.”</p>}
      <div className="mt-2 flex gap-2">
        <button className="btn btn-main" disabled={busy || !spot || !text.trim()}><Icon name="send" />Send</button>
        <button type="button" className="btn" onClick={() => onClose(false)}>Cancel</button>
      </div>
    </form>
  )
}
