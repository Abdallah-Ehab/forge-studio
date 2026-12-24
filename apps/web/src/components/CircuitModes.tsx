import { useUi } from '@/state/ui'
import { Segmented } from './ui'

/** Switches the circuit tab between the circuit itself, recorded simulations of it, and the breadboard or circuit board made from it. */
export function CircuitModes() {
  const mode = useUi((s) => s.circuitMode)
  return (
    <Segmented label="Show" value={mode === 'design' ? 'edit' : mode} onChange={(circuitMode) => useUi.getState().set({ circuitMode })}
      options={[{ value: 'edit', label: 'Build and try' }, { value: 'runs', label: 'Recordings' }, { value: 'breadboard', label: 'Breadboard' }, { value: 'board', label: 'Board' }]} />
  )
}
