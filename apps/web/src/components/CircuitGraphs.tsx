import { useMemo } from 'react'
import type { RunFrames } from '@/lib/frames'
import type { Playback } from '@/state/playback'
import { GraphStack } from './Panes'
import { addTrace, Scope, useZoom, type Trace } from './Scope'

export interface ScopeChoice { volts: Trace[]; amps: Trace[] }

/** The voltage and current graphs under a circuit. */
export function CircuitGraphs({ id, run, version, scope, onScope, playback, follow }: {
  id: string; run: RunFrames; version: number; scope: ScopeChoice; onScope: (s: ScopeChoice) => void; playback: Playback; follow?: number
}) {
  const [zoom, onZoom] = useZoom(run)
  const [volts, amps] = useMemo(() => ['V(', 'I('].map((p) => run.channels.filter((c) => c.startsWith(p)).sort((a, b) => a.localeCompare(b, 'en', { numeric: true }))) as [string[], string[]], [run])
  const toggle = (key: keyof ScopeChoice) => (ch: string) => {
    const list = scope[key]
    onScope({ ...scope, [key]: list.some((t) => t.channel === ch) ? list.filter((t) => t.channel !== ch) : addTrace(list, ch) })
  }
  const shared = follow ? { run, version, playback, follow } : { run, version, playback, zoom, onZoom }
  return (
    <GraphStack id={id}>
      <Scope {...shared} title="Voltage" unit="V" traces={scope.volts} choices={volts} onToggle={toggle('volts')} onRemove={toggle('volts')} />
      <Scope {...shared} title="Current" unit="A" traces={scope.amps} choices={amps} onToggle={toggle('amps')} onRemove={toggle('amps')} />
    </GraphStack>
  )
}
