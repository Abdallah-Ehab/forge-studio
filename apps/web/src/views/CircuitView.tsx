import { CircuitModes } from '@/components/CircuitModes'
import { useStudio } from '@/state/studio'
import { useUi } from '@/state/ui'
import { BenchView } from './BenchView'
import { BoardView } from './BoardView'
import { BreadboardView } from './BreadboardView'
import { CircuitSimView } from './CircuitSimView'
import { SchematicView } from './SchematicView'

export function CircuitView() {
  const mode = useUi((s) => s.circuitMode)
  const replaying = useStudio((s) => s.replay !== null)
  if (mode === 'runs') return <CircuitSimView />
  if (!replaying) return mode === 'breadboard' ? <BreadboardView /> : mode === 'board' ? <BoardView /> : <BenchView />
  return (
    <div className="flex h-full flex-col">
      <div className="flex items-center gap-4 border-b border-edge bg-panel px-3 py-1.5 text-sm text-soft"><CircuitModes />You’re watching a replay, so the circuit can’t be changed.</div>
      <div className="min-h-0 flex-1"><SchematicView /></div>
    </div>
  )
}
