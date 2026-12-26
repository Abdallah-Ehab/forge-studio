// A circuit with 300 components and an assembly with 200 parts, for performance checks.
import { encodeFrames } from '@/lib/frames'
import type { ComponentInstance, Joint, Net, PartInstance, SimFrameBatch } from '@/types/forge'
import { mockPart, Q } from './parts'
import { buildActs, makeRun, type Step } from './session'

const ROWS = 15
const COLS = 20

function batches(run_id: string, kind: SimFrameBatch['kind'], dt: number, frames: number, channels: string[], f: (c: number, t: number) => number): Step[] {
  const per = Math.floor(48_000 / (channels.length * 4))
  const out: Step[] = []
  for (let i = 0; i < frames; i += per) {
    const n = Math.min(per, frames - i)
    const a = new Float32Array(n * channels.length)
    for (let r = 0; r < n; r++) for (let c = 0; c < channels.length; c++) a[r * channels.length + c] = f(c, (i + r) * dt)
    out.push({ wait: 0, type: 'sim.frame_batch', actor: 'agent', data: { run_id, kind, t0: i * dt, dt, channels, frames: encodeFrames(a) } })
  }
  return out
}

export function stressSteps(): Step[] {
  const step = (type: Step['type'], data: Step['data']): Step => ({ wait: 0, type, actor: 'agent', data })
  const project = buildActs()[0]!.steps[0]!.data
  // Each row is a chain of parts in series, so one current runs through all of it.
  const parts: ComponentInstance[] = []
  const nets: Net[] = []
  for (let r = 0; r < ROWS; r++) {
    for (let c = 0; c < COLS; c++) {
      parts.push({
        ref: `R${r * COLS + c + 1}`, component_id: 'demo-resistor', category: 'passive', value: Q(100, 'ohm'), params: {},
        pins: ['1', '2'].map((id) => ({ id, name: id, kind: 'passive', footprint_pad: null, description: '' })),
        position: { x: 6 + c * 6, y: 5 + r * 5, rotation: 0, mirrored: false },
      })
      const pins = [...(c ? [{ ref: `R${r * COLS + c}`, pin: '2' }] : []), { ref: `R${r * COLS + c + 1}`, pin: '1' }]
      if (c) nets.push({ name: `N${r}_${c}`, kind: 'signal', route: [], pins })
    }
  }
  const spice = [...nets.map((n) => `V(${n.name})`), ...parts.map((p) => `I(${p.ref})`)]
  const row = (ref: number) => Math.floor(ref / COLS)

  const instances: PartInstance[] = []
  const joints: Joint[] = []
  const kinds = ['gear_12', 'gear_36', 'gearmotor', 'base', 'yoke', 'cradle']
  for (let i = 0; i < 200; i++) {
    const at = { value: [((i % 14) - 7) * 55, (Math.floor(i / 14) - 7) * 55, 20], unit: 'mm' } as PartInstance['transform']['translation']
    instances.push({ id: `p${i}`, part_id: kinds[i % kinds.length]!, transform: { translation: at, rotation: [1, 0, 0, 0] } })
    joints.push({
      id: `j${i}`, kind: 'revolute', parent: null, child: `p${i}`, origin: at, axis: [0, 0, 1], limits: null, damping: null, friction: null,
      driver_joint_id: null, driven_joint_id: null, ratio: null, lead: null, backlash: null, efficiency: 1,
    })
  }
  return [
    { wait: 0, type: 'project.created', actor: 'user', data: project },
    ...parts.map((p) => step('circuit.component_added', p)), ...nets.map((n) => step('circuit.net_connected', n)),
    step('sim.started', { run_id: 'big-spice', kind: 'spice_tran', title: '300 components', circuit: null, floor: null, things: null }),
    ...batches('big-spice', 'spice_tran', 1e-4, 240, spice, (c, t) => (c < nets.length ? 5 * (1 - ((c % (COLS - 1)) + 1) / COLS) : 0.02 * Math.sin(t * 300 + row(c - nets.length)))),
    step('sim.completed', makeRun('big-spice', 'spice_tran', '300 components', {})),
    ...kinds.map((k) => step('cad.part_created', mockPart(k))),
    step('assembly.changed', { name: 'main', instances, joints, actuators: [], loads: [] }),
    step('sim.started', { run_id: 'big-motion', kind: 'mujoco', title: '200 parts', circuit: null, floor: null, things: null }),
    ...batches('big-motion', 'mujoco', 1 / 60, 240, joints.map((j) => `q(${j.id})`), (c, t) => t * (1 + (c % 5))),
    step('sim.completed', makeRun('big-motion', 'mujoco', '200 parts', {})),
  ]
}
