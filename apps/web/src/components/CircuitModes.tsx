import { useUi } from '@/state/ui'
import { Segmented } from './ui'

/** Switches the circuit tab between the circuit itself and the recorded simulations of the agent. */
export function CircuitModes() {
  const mode = useUi((s) => s.circuitMode)
  return (
    <Segmented label="Show" value={mode === 'runs' ? 'runs' : 'edit'} onChange={(circuitMode) => useUi.getState().set({ circuitMode })}
      options={[{ value: 'edit', label: 'Build and try' }, { value: 'runs', label: 'Recordings' }]} />
  )
}
