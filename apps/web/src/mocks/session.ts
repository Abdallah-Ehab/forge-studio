// The recorded demo session: a pan-tilt camera mount, from prompt to approved design.
// Demo data only. Part ids start with "demo-" where no real, sourced part is meant.
import type {
  Actor, Assembly, CalcStep, ComponentInstance, EventPayloads, EventType, Gate, Net, Params, Proposal, ProposalOption,
  Requirement, SimCheck, SimRun, Stage,
} from '@/types/forge'
import { mockAssembly, mockPart, Q } from './parts'
import { simulateCircuit, simulateMotion } from './sims'

export interface Step { wait: number; type: EventType; actor: Actor; data: EventPayloads[EventType] }
export interface Act { gate: Gate | null; steps: Step[] }

export const PROJECT_ID = 'demo-pan-tilt'
const TS = '2026-12-22T09:00:00Z'

class Script {
  steps: Step[] = []
  private n = 0
  constructor(private readonly tag: string) {}

  push<K extends EventType>(type: K, data: EventPayloads[K], wait = 250, actor: Actor = 'agent'): this {
    this.steps.push({ wait, type, actor, data })
    return this
  }
  say(text: string, wait = 700): this { return this.push('agent.message', { text, message_id: null, final: true }, wait) }
  think(text: string): this { return this.push('agent.thinking_summary', { text }, 500) }
  stage(from_stage: Stage, to_stage: Stage): this {
    return this.push('workflow.stage_changed', { from_stage, to_stage, reason: '', stale_stages: [] }, 200, 'system')
  }
  tool(name: string, title: string, args: Record<string, unknown>, inside: (s: Script) => void = () => {}, result: Record<string, unknown> | null = {}): this {
    const call_id = `${this.tag}-${++this.n}`
    this.push('agent.tool_call', { call_id, name, title, args }, 350)
    inside(this)
    return this.push('agent.tool_result', { call_id, name, title, ok: true, duration_s: 0.4, result, error: null, truncated: false }, 200)
  }
}

export function makeRun(id: string, kind: SimRun['kind'], title: string, extra: Partial<SimRun>): SimRun {
  return {
    id, kind, title, inputs_hash: `demo-${id}`, design_hash: null, parameters: {}, status: 'completed', verdict: 'pass',
    results_ref: null, checks: [], derivation: [], markers: [], assumptions: [], error: null, created_at: TS, completed_at: TS,
    ...extra,
  }
}
const check = (name: string, expected: SimCheck['expected'], actual: SimCheck['actual'], passed: boolean, extra: Partial<SimCheck> = {}): SimCheck =>
  ({ name, expected, actual, passed, severity: 'error', message: '', requirement_ids: [], joint_id: null, refs: [], ...extra })

const req = (id: string, text: string, category: Requirement['category'], target: Requirement['target'], comparator: Requirement['comparator'], tags: string[] = [], source: Requirement['source'] = 'ai', metric: string | null = null): Requirement =>
  ({ id, text, category, metric, target, comparator, tolerance: null, priority: 'must', source, tags })

export const requirements: Requirement[] = [
  req('R1', 'Carries the camera on the tilt axis', 'performance', Q(300, 'g'), 'ge', ['mechanical'], 'user', 'payload'),
  req('R2', 'Pans left and right of centre', 'performance', Q(90, 'degree'), 'ge', ['mechanical'], 'user', 'pan range'),
  req('R3', 'Tilts up and down from level', 'performance', Q(45, 'degree'), 'ge', ['mechanical'], 'user', 'tilt range'),
  req('R4', 'Moves fast enough to follow a walking person', 'performance', Q(60, 'degree/s'), 'ge', ['mechanical'], 'ai', 'axis speed'),
  req('R5', 'Keeps the supply above the microcontroller’s limit', 'constraint', Q(4.75, 'V'), 'ge', ['electrical'], 'ai', 'supply voltage'),
  req('R6', 'Keeps motor current inside the driver’s limit', 'constraint', Q(1.5, 'A'), 'le', ['electrical'], 'ai', 'motor current'),
  req('R7', 'Shows a status light while running', 'functional', null, 'eq', ['electrical'], 'ai'),
]

const option = (id: string, title: string, summary: string, params: Params, pros: string[], cons: string[], metrics: Params = {}, scores: Record<string, number> = {}, preview_path: string | null = null): ProposalOption =>
  ({ id, title, summary, params, metrics, scores, pros, cons, preview_path })
const proposal = (id: string, gate: Gate, stage: Stage, title: string, summary: string, options: ProposalOption[], recommended: string, evidence_run_ids: string[] = [], assumptions: string[] = []): Proposal =>
  ({ id, gate, stage, title, summary, options, recommended_option_id: recommended, evidence_run_ids, assumptions, kind: null, status: 'draft', created_at: TS })

function submit(s: Script, p: Proposal): void {
  s.tool('proposal_create', 'Create proposal', { title: p.title }, (x) => x.push('proposal.created', p, 200))
  s.tool('workflow_request_approval', 'Request approval', { proposal_id: p.id }, (x) => {
    x.push('gate.awaiting', { gate: p.gate, proposal: { ...p, status: 'pending' } }, 200)
  })
}

// --- Circuit --------------------------------------------------------------------------------------

type PinKind = ComponentInstance['pins'][number]['kind']
const comp = (ref: string, component_id: string, category: ComponentInstance['category'], value: ComponentInstance['value'], pins: [string, PinKind][], x: number, y: number, rotation: 0 | 90 | 180 | 270 = 0): ComponentInstance => ({
  ref, component_id, category, value, params: {}, position: { x, y, rotation, mirrored: false },
  pins: pins.map(([id, kind]) => ({ id, name: id, kind, footprint_pad: null, description: '' })),
})
const P: [string, PinKind][] = [['1', 'passive'], ['2', 'passive']]

export const components: ComponentInstance[] = [
  comp('J1', 'demo-usb-c-power', 'connector', Q(5, 'V'), [['VBUS', 'power_out'], ['GND', 'ground']], 4, 14),
  comp('U1', 'esp32-devkitc', 'mcu', 'ESP32-DevKitC', [['5V', 'power_in'], ['GND', 'ground'], ['IO25', 'output'], ['IO26', 'output'], ['IO32', 'output'], ['IO33', 'output'], ['IO2', 'output']], 22, 16),
  comp('U2', 'drv8833', 'driver', 'DRV8833', [['VM', 'power_in'], ['GND', 'ground'], ['AIN1', 'input'], ['AIN2', 'input'], ['BIN1', 'input'], ['BIN2', 'input'], ['AOUT1', 'output'], ['AOUT2', 'output'], ['BOUT1', 'output'], ['BOUT2', 'output']], 42, 15),
  comp('M1', 'demo-gearmotor', 'motor', 'Pan motor', P, 60, 11, 90),
  comp('M2', 'demo-gearmotor', 'motor', 'Tilt motor', P, 60, 20, 90),
  comp('R1', 'demo-resistor', 'passive', Q(330, 'ohm'), P, 32, 26),
  comp('D1', 'demo-led', 'semiconductor', 'Status LED', [['A', 'passive'], ['K', 'passive']], 40, 26),
]
export const capacitor = comp('C1', 'demo-capacitor', 'passive', Q(4700, 'uF'), P, 13, 21, 90)

const net = (name: string, kind: Net['kind'], ...pins: string[]): Net => ({
  name, kind, route: [], pins: pins.map((p) => { const i = p.indexOf('.'); return { ref: p.slice(0, i), pin: p.slice(i + 1) } }),
})
export const nets: Net[] = [
  net('+5V', 'power', 'J1.VBUS', 'U1.5V', 'U2.VM'),
  net('GND', 'ground', 'J1.GND', 'U1.GND', 'U2.GND', 'D1.K'),
  net('PAN_FWD', 'signal', 'U1.IO25', 'U2.AIN1'),
  net('PAN_REV', 'signal', 'U1.IO26', 'U2.AIN2'),
  net('TILT_FWD', 'signal', 'U1.IO32', 'U2.BIN1'),
  net('TILT_REV', 'signal', 'U1.IO33', 'U2.BIN2'),
  net('PAN_A', 'signal', 'U2.AOUT1', 'M1.1'),
  net('PAN_B', 'signal', 'U2.AOUT2', 'M1.2'),
  net('TILT_A', 'signal', 'U2.BOUT1', 'M2.1'),
  net('TILT_B', 'signal', 'U2.BOUT2', 'M2.2'),
  net('STATUS', 'signal', 'U1.IO2', 'R1.1'),
  net('LED_A', 'signal', 'R1.2', 'D1.A'),
]
const withCap = [
  net('+5V', 'power', 'J1.VBUS', 'U1.5V', 'U2.VM', 'C1.1'),
  net('GND', 'ground', 'J1.GND', 'U1.GND', 'U2.GND', 'D1.K', 'C1.2'),
]

function spice(s: Script, id: string, title: string, cap: number): boolean {
  const sim = simulateCircuit(id, cap)
  const railOk = sim.minRail >= 4.75
  s.tool('spice_run', 'Run circuit simulation', { analysis: 'transient', stop: Q(200, 'ms') }, (x) => {
    x.push('sim.started', { run_id: id, kind: 'spice_tran', title, circuit: null, floor: null, things: null }, 200)
    sim.batches.forEach((b, i) => {
      x.push('sim.frame_batch', b, 160)
      x.push('sim.progress', { run_id: id, call_id: null, fraction: (i + 1) / sim.batches.length, message: 'Transient analysis' }, 20)
    })
    x.push('sim.completed', makeRun(id, 'spice_tran', title, {
      verdict: railOk ? 'pass' : 'fail',
      parameters: { stop: Q(200, 'ms') },
      checks: [
        check('Supply stays above 4.75 V', Q(4.75, 'V'), Q(Number(sim.minRail.toFixed(3)), 'V'), railOk, { requirement_ids: ['R5'], refs: ['J1'], message: railOk ? '' : 'The supply dips while both motors draw starting current.' }),
        check('Motor current under 1.5 A', Q(1.5, 'A'), Q(Number(sim.peakMotor.toFixed(3)), 'A'), sim.peakMotor < 1.5, { requirement_ids: ['R6'], refs: ['U2'] }),
        check('Status light is on', Q(2, 'mA'), Q(3.94, 'mA'), true, { requirement_ids: ['R7'], refs: ['D1'] }),
      ],
      assumptions: ['Supply cable and connector resistance taken as 0.3 Ω', 'Motors modelled as resistance, inductance and back-EMF', 'Microcontroller modelled as a constant 85 mA load'],
    }), 250)
  })
  return railOk
}

// --- Calculations and mechanisms -------------------------------------------------------------------

const step = (title: string, formula: string, substitution: string, result: CalcStep['result'], source: string | null = null): CalcStep =>
  ({ title, formula, substitution, result, source })

export const torqueCalc = makeRun('calc-tilt-torque', 'engcalc', 'Tilt axis load torque', {
  derivation: [
    step('Weight held by the axis', 'F = m · g', '0.300 kg · 9.81 m/s²', Q(2.94, 'N')),
    step('Holding torque at level', 'T = F · r', '2.94 N · 12 mm', Q(35.3, 'mN*m')),
    step('Torque to accelerate', 'T = J · α', '1.3e-3 kg·m² · 8 rad/s²', Q(10.4, 'mN*m')),
    step('Motor stall torque over load', 'n = T_stall / T_load', '105 mN·m / 45.7 mN·m', 2.3),
  ],
  assumptions: ['Camera centre of mass 12 mm from the tilt axis', 'Cradle mass not included'],
  checks: [check('Safety factor at least 2', 2, 2.3, true)],
})

const mechanisms = [
  option('direct', 'Direct-drive gearmotor', 'The motor’s own gearbox turns the axis with nothing in between.',
    { ratio: 1, stall_torque: Q(105, 'mN*m') }, ['Fewest parts', 'No added backlash'], ['Little torque in reserve', 'Doesn’t hold position without power'],
    { cost: 'Low', no_load_speed: Q(800, 'degree/s') }, { Precision: 6, Speed: 9, Torque: 3, Quiet: 7, Cost: 9, Simplicity: 9 }),
  option('spur', 'Gearmotor with 3:1 spur gears', 'A 12-tooth pinion drives a 36-tooth gear on the axis.',
    { ratio: 3, stall_torque: Q(283, 'mN*m') }, ['About 2.7 times the torque', 'Gears can be printed'], ['Adds backlash', 'Needs accurate gear spacing'],
    { cost: 'Low', no_load_speed: Q(267, 'degree/s') }, { Precision: 5, Speed: 6, Torque: 7, Quiet: 4, Cost: 7, Simplicity: 6 }),
  option('worm', 'Gearmotor with worm gear', 'A worm turns a wheel on the axis and locks when it stops.',
    { ratio: 30 }, ['Holds position without power', 'High torque'], ['Slow', 'Low efficiency'],
    { cost: 'Medium', no_load_speed: Q(27, 'degree/s') }, { Precision: 8, Speed: 2, Torque: 10, Quiet: 8, Cost: 5, Simplicity: 4 }),
]

// --- Mechanics --------------------------------------------------------------------------------------

function buildAssembly(s: Script, a: Assembly, id: string): void {
  s.tool('assembly_add_part', 'Add part to assembly', { instance_id: id }, (x) => x.push('assembly.changed', a, 250))
}

function motion(s: Script, id: string, title: string, ratio: number): void {
  const sim = simulateMotion(id, ratio)
  const ok = sim.stallAt === null
  const deg = Number(((sim.maxTilt * 180) / Math.PI).toFixed(1))
  s.tool('mjsim_run_scenario', 'Run motion simulation', { scenario: 'Full pan and tilt sweep' }, (x) => {
    x.push('sim.started', { run_id: id, kind: 'mujoco', title, circuit: null, floor: null, things: null }, 200)
    sim.batches.forEach((b, i) => {
      x.push('sim.frame_batch', b, 200)
      x.push('sim.progress', { run_id: id, call_id: null, fraction: (i + 1) / sim.batches.length, message: 'Rigid-body simulation' }, 20)
    })
    x.push('sim.completed', makeRun(id, 'mujoco', title, {
      verdict: ok ? 'pass' : 'fail',
      checks: [
        // As in real runs: checks that measure a requirement come first and carry its id, the others carry none.
        check('R1: payload of camera', Q(300, 'g'), Q(300, 'g'), true, { requirement_ids: ['R1'], refs: ['camera'] }),
        check('R2: highest_position of pan', Q(90, 'degree'), Q(90, 'degree'), true, { joint_id: 'pan', requirement_ids: ['R2'] }),
        check('R3: highest_position of tilt', Q(45, 'degree'), Q(deg, 'degree'), deg >= 44, { joint_id: 'tilt', requirement_ids: ['R3'], message: ok ? '' : 'The tilt motor stalls and the camera drops.' }),
        check('tilt: torque available', Q(Math.round(sim.avail * 1000), 'mN*m'), Q(Math.round(sim.peakReq * 1000), 'mN*m'), ok, { joint_id: 'tilt', refs: ['tilt_motor'] }),
      ],
      markers: ok ? [] : [{ t: Q(Number(sim.stallAt!.toFixed(2)), 's'), kind: 'stall', message: 'Tilt motor stalls', ref: 'tilt_motor' }],
      assumptions: ['Rigid parts', 'Friction in the tilt bearings taken as 4 mN·m'],
    }), 250)
  })
}

// --- The session ------------------------------------------------------------------------------------

export function buildActs(): Act[] {
  const a1 = new Script('a1')
  a1.push('project.created', {
    id: PROJECT_ID, name: 'Pan-tilt camera mount', description: 'A motorized pan-tilt mount for a small camera.', stage: 'INTAKE',
    created_at: TS, updated_at: TS, llm_config: null, pending_gate: null, pending_proposal_id: null, return_stage: null,
    kind: 'full', approved_gates: {}, stale_stages: [], archived: false,
  }, 100, 'user')
    .push('user.message', { spot: null, text: 'I want a motorized pan-tilt mount for my 300 g camera. It should turn 90° each way, tilt 45° up and down, and run from USB-C.' }, 400, 'user')
    .stage('INTAKE', 'REQUIREMENTS')
    .say('I’ll turn that into measurable requirements first. I’m assuming it should move at least 60° per second, so it can follow a person walking past.')
    .tool('requirements_set', 'Set requirements', { count: requirements.length }, (s) => s.push('requirements.changed', { requirements }, 250))
    .stage('REQUIREMENTS', 'CONCEPT')
  submit(a1, proposal('prop-concept', 'G1', 'CONCEPT', 'Mount layout', 'Two layouts meet the range and payload. The yoke keeps the camera close to both axes, so the motors work less.', [
    option('yoke', 'Yoke mount', 'The camera sits between two arms, on the tilt axis.', { height: Q(140, 'mm'), footprint: Q(96, 'mm'), printed_parts: 3 },
      ['Camera weight is supported on both sides', 'Low motor load'], ['Camera width is limited to 60 mm'], { mass: Q(550, 'g') }, {}, 'concepts/yoke.glb'),
    option('l-bracket', 'L-bracket mount', 'The camera hangs from one side arm.', { height: Q(125, 'mm'), footprint: Q(110, 'mm'), printed_parts: 2 },
      ['Any camera width fits', 'One part fewer'], ['The arm flexes under load', 'More motor load'], { mass: Q(510, 'g') }, {}, 'concepts/l-bracket.glb'),
  ], 'yoke', [], ['Printed in PLA']))

  const a2 = new Script('a2')
  a2.stage('CONCEPT', 'ELECTRONICS_DESIGN')
    .say('Yoke mount it is. Next is the circuit: an ESP32 controls a dual motor driver, all from the 5 V USB-C supply.')
  for (const c of components) {
    a2.tool('circuit_add_component', 'Add component', { ref: c.ref, component_id: c.component_id }, (s) => s.push('circuit.component_added', c, 150))
  }
  for (const n of nets) {
    a2.tool('circuit_connect', 'Connect pins', { net: n.name, pins: n.pins.map((p) => `${p.ref}.${p.pin}`) }, (s) => s.push('circuit.net_connected', n, 100))
  }
  a2.tool('circuit_validate', 'Check circuit', {}).stage('ELECTRONICS_DESIGN', 'ELECTRONICS_SIM')
  spice(a2, 'spice-1', 'Motor start, no capacitor', 0)
  a2.say('The supply drops too low when the motors start, which could reset the ESP32. A 4700 µF capacitor next to the supply can cover that short peak.')
    .tool('circuit_add_component', 'Add component', { ref: 'C1', component_id: 'demo-capacitor' }, (s) => s.push('circuit.component_added', capacitor, 200))
  for (const n of withCap) {
    a2.tool('circuit_connect', 'Connect pins', { net: n.name, pins: ['C1'] }, (s) => s.push('circuit.net_connected', n, 100))
  }
  spice(a2, 'spice-2', 'Motor start, with capacitor', 4.7e-3)
  submit(a2, proposal('prop-circuit', 'G2', 'ELECTRONICS_SIM', 'Control and motor circuit', 'The supply now stays in range while both motors start and reverse. The first version failed this check.', [
    option('main', 'ESP32 with DRV8833', 'One dual driver runs both motors.', { supply: Q(5, 'V'), components: 8 }, ['Every electrical check passes'], ['The capacitor adds height']),
  ], 'main', ['spice-1', 'spice-2'], ['Supply cable resistance taken as 0.3 Ω']))

  const a3 = new Script('a3')
  a3.stage('ELECTRONICS_SIM', 'ACTUATION_SELECTION')
    .tool('calc_load_torque', 'Calculate load torque', { axis: 'tilt' }, (s) => s.push('calc.completed', torqueCalc, 200))
  submit(a3, proposal('prop-mech', 'G3', 'ACTUATION_SELECTION', 'Tilt drive', 'By hand calculation, direct drive has 2.3 times the torque needed, with the fewest parts. The simulation will confirm it.', mechanisms, 'direct', ['calc-tilt-torque'], ['Camera centre of mass 12 mm from the tilt axis']))

  const a4 = new Script('a4')
  a4.stage('ACTUATION_SELECTION', 'MECH_DESIGN').say('Building the parts now, starting from the base.')
  const order = [['base', 'base'], ['gearmotor', 'pan_motor'], ['yoke', 'yoke'], ['cradle', 'cradle'], ['camera', 'camera'], [null, 'tilt_motor']] as const
  order.forEach(([part, id], i) => {
    if (part) a4.tool('cad_create_part', 'Create part', { name: mockPart(part).name }, (s) => s.push('cad.part_created', mockPart(part), 250))
    buildAssembly(a4, mockAssembly(false, i + 1), id)
  })
  a4.tool('assembly_check_interference', 'Check for collisions', {}, undefined, { report: { ok: true, interferences: [] } })
    .stage('MECH_DESIGN', 'MECH_SIM')
  motion(a4, 'motion-1', 'Direct drive', 1)
  a4.think('Required torque passes the limit as the tilt speeds up. The hand calculation left out the cradle, and its centre of mass is further out than assumed.')
    .say('The tilt motor stalls. My hand calculation left out the cradle’s weight. A 3:1 gear stage gives about 2.7 times the torque and is still fast enough.')
    .stage('MECH_SIM', 'MECH_DESIGN')
  for (const id of ['gear_12', 'gear_36']) {
    a4.tool('cad_create_part', 'Create part', { name: mockPart(id).name }, (s) => s.push('cad.part_created', mockPart(id), 250))
  }
  buildAssembly(a4, mockAssembly(true), 'tilt_gear')
  a4.tool('assembly_check_interference', 'Check for collisions', {}, undefined, {
    report: { ok: false, interferences: [{ a: 'yoke', b: 'tilt_gear', volume: Q(214, 'mm^3'), center: { value: [0, -40.5, 94], unit: 'mm' }, joint_positions: {} }] },
  })
    .say('The large gear touches the yoke arm by about 1 mm. That’s inside the clearance I can cut into the arm, so I’m noting it for the final part.')
    .stage('MECH_DESIGN', 'MECH_SIM')
  motion(a4, 'motion-2', '3:1 gears', 3)
  submit(a4, proposal('prop-final', 'G4', 'MECH_SIM', 'Final design', 'With 3:1 gears the tilt axis completes the full sweep without stalling. Direct drive stalled in the same test.', [
    option('geared', 'Yoke mount with geared tilt', 'Direct-drive pan, 3:1 geared tilt.', { mass: Q(570, 'g'), parts: 8 }, ['Every motion check passes'], ['Gear noise while tilting', 'The large gear still overlaps the yoke arm by 214 mm³; the arm needs a clearance cut']),
  ], 'geared', ['motion-1', 'motion-2'], ['Rigid parts', 'Bearing friction taken as 4 mN·m']))

  const a5 = new Script('a5')
  a5.stage('MECH_SIM', 'OUTPUTS').say('The design is approved.')
  return [
    { gate: 'G1', steps: a1.steps }, { gate: 'G2', steps: a2.steps }, { gate: 'G3', steps: a3.steps },
    { gate: 'G4', steps: a4.steps }, { gate: null, steps: a5.steps },
  ]
}
