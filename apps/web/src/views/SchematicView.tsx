import { SchematicSurface } from '@/components/SchematicSurface'
import { Empty } from '@/components/ui'
import { useStudio } from '@/state/studio'
import { useUi } from '@/state/ui'

export function SchematicView() {
  const circuit = useStudio((s) => s.view.circuit)
  const fresh = useStudio((s) => s.view.fresh)
  const selection = useUi((s) => s.selection)
  const select = useUi((s) => s.select)
  if (!circuit.components.length) {
    return <Empty title="No circuit yet">Components and wires will appear here as the agent adds them, once you’ve approved a concept.</Empty>
  }
  return <SchematicSurface circuit={circuit} selection={selection} onSelect={select} fresh={fresh} />
}
