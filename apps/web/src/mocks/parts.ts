import type { Assembly, Joint, Params, Part, PartInstance, Quantity, QuantityVec3 } from '@/types/forge'
import { box, cyl, gear, toGlb, type Mesh } from './mesh'

type P3 = [number, number, number]
export const Q = (value: number, unit: string): Quantity => ({ value, unit })
const mm = (value: P3): QuantityVec3 => ({ value, unit: 'mm' })

interface Def { id: string; name: string; mesh: Mesh; mass: number; material: string; params: Params; generator?: string }
const def = (id: string, name: string, mesh: Mesh, mass: number, material: string, params: Params, generator?: string): Def =>
  ({ id, name, mesh, mass, material, params, generator })

const PRINT: P3 = [0.07, 0.13, 0.17]
const PRINT2: P3 = [0.26, 0.33, 0.35]
const DARK: P3 = [0.015, 0.018, 0.02]
const STEEL: P3 = [0.35, 0.37, 0.39]
const BRASS: P3 = [0.5, 0.3, 0.07]

const defs: Def[] = [
  def('base', 'Base', toGlb('base', [cyl(48, 8, [0, 0, 4]), cyl(24, 26, [0, 0, 21])], PRINT, 0.05), 92, 'PLA',
    { diameter: Q(96, 'mm'), height: Q(34, 'mm'), wall: Q(3, 'mm') }),
  def('yoke', 'Pan yoke', toGlb('yoke', [cyl(34, 6, [0, 0, 3]), box([34, 6, 78], [0, -37, 39]), box([34, 6, 78], [0, 37, 39]), box([34, 80, 6], [0, 0, 6])], PRINT2, 0.05), 78, 'PLA',
    { inner_width: Q(68, 'mm'), arm_height: Q(78, 'mm'), arm_thickness: Q(6, 'mm') }),
  def('cradle', 'Tilt cradle', toGlb('cradle', [box([46, 60, 5], [4, 0, -18]), box([24, 4, 36], [0, -30, -4]), box([24, 4, 36], [0, 30, -4]), cyl(4, 14, [0, -36, 0], 'y'), cyl(4, 14, [0, 36, 0], 'y')], PRINT, 0.05), 44, 'PLA',
    { width: Q(64, 'mm'), depth: Q(46, 'mm'), shaft: Q(8, 'mm') }),
  def('camera', 'Camera payload', toGlb('camera', [box([34, 48, 32], [6, 0, 2]), cyl(13, 22, [32, 0, 3], 'x'), cyl(10, 3, [44, 0, 3], 'x')], DARK, 0.4), 300, 'payload',
    { mass: Q(300, 'g') }),
  def('gearmotor', 'DC gearmotor', toGlb('gearmotor', [cyl(8, 24, [0, 0, -16], 'z'), cyl(7, 9, [0, 0, -1], 'z'), cyl(1.5, 9, [0, 0, 7], 'z')], STEEL, 0.8), 18, 'bought part',
    { shaft: Q(3, 'mm'), stall_torque: Q(105, 'mN*m') }),
  def('gear_12', 'Pinion, 12 teeth', toGlb('gear_12', [gear(12, 1, 6, [0, 0, 0], 'y')], BRASS, 0.7), 3, 'brass',
    { teeth: 12, module: Q(1, 'mm'), face_width: Q(6, 'mm') }, 'spur_gear'),
  def('gear_36', 'Gear, 36 teeth', toGlb('gear_36', [gear(36, 1, 6, [0, 0, 0], 'y')], BRASS, 0.7), 14, 'brass',
    { teeth: 36, module: Q(1, 'mm'), face_width: Q(6, 'mm') }, 'spur_gear'),
]

const glbs = new Map(defs.map((d) => [`mechanical/exports/${d.id}.glb`, d.mesh.glb]))
const cam = [box([34, 48, 32], [6, 0, 94]), cyl(13, 22, [32, 0, 97], 'x')]
glbs.set('concepts/yoke.glb', toGlb('yoke', [cyl(48, 8, [0, 0, 4]), cyl(24, 26, [0, 0, 21]), box([34, 80, 6], [0, 0, 42]), box([34, 6, 78], [0, -37, 75]), box([34, 6, 78], [0, 37, 75]), ...cam], PRINT2, 0.05).glb)
glbs.set('concepts/l-bracket.glb', toGlb('l-bracket', [cyl(55, 8, [0, 0, 4]), cyl(24, 26, [0, 0, 21]), box([34, 80, 6], [0, 0, 42]), box([34, 6, 78], [0, -37, 75]), ...cam], PRINT2, 0.05).glb)

export const mockGlb = (path: string): ArrayBuffer | undefined => glbs.get(path)

export function mockPart(id: string): Part {
  const d = defs.find((x) => x.id === id)!
  return {
    id, name: d.name, script_path: `mechanical/parts/${id}.py`, generator: d.generator ?? null, file: null, component_id: null,
    parameters: d.params, material: d.material, mass: Q(d.mass, 'g'), center_of_mass: null, inertia: null, mirrored: false, edges: [], hollow: null, holes: [], snaps: [], piece: null, combined: null,
    bounding_box: { min: mm(d.mesh.min), max: mm(d.mesh.max) },
    exports: { step: `mechanical/exports/${id}.step`, stl: `mechanical/exports/${id}.stl`, glb: `mechanical/exports/${id}.glb` },
  }
}

const inst = (id: string, part_id: string, at: P3, rotation: [number, number, number, number] = [1, 0, 0, 0]): PartInstance =>
  ({ id, part_id, transform: { translation: mm(at), rotation } })
const joint = (id: string, kind: Joint['kind'], parent: string | null, child: string | null, at: P3, axis: P3, extra: Partial<Joint> = {}): Joint => ({
  id, kind, parent, child, origin: mm(at), axis, limits: null, damping: null,
  friction: null, driver_joint_id: null, driven_joint_id: null, ratio: null, lead: null, backlash: null, efficiency: 1, ...extra,
})
const limit = (d: number) => ({ limits: { lower: Q(-d, 'degree'), upper: Q(d, 'degree') } })

const S = Math.SQRT1_2
const Z = 94 // tilt axis height
const PINION_X = -24 // centre distance of 12 and 36 teeth at module 1

/** The first `n` instances, for showing the build step by step. */
export function mockAssembly(geared: boolean, n = 99): Assembly {
  const instances: PartInstance[] = [
    inst('base', 'base', [0, 0, 0]),
    inst('pan_motor', 'gearmotor', [0, 0, 28]),
    inst('yoke', 'yoke', [0, 0, 36]),
    inst('cradle', 'cradle', [0, 0, Z]),
    inst('camera', 'camera', [0, 0, Z]),
    // Shaft along +Y, pointing at the cradle.
    inst('tilt_motor', 'gearmotor', geared ? [PINION_X, -56, Z] : [0, -52, Z], [S, -S, 0, 0]),
    ...(geared ? [inst('pinion', 'gear_12', [PINION_X, -47, Z]), inst('tilt_gear', 'gear_36', [0, -47, Z])] : []),
  ].slice(0, n)
  const has = new Set(instances.map((i) => i.id))
  const joints = [
    joint('base_mount', 'fixed', null, 'base', [0, 0, 0], [0, 0, 1]),
    joint('pan_motor_mount', 'fixed', 'base', 'pan_motor', [0, 0, 28], [0, 0, 1]),
    joint('pan', 'revolute', 'base', 'yoke', [0, 0, 36], [0, 0, 1], limit(90)),
    joint('tilt', 'revolute', 'yoke', 'cradle', [0, 0, Z], [0, -1, 0], limit(45)),
    joint('camera_mount', 'fixed', 'cradle', 'camera', [0, 0, Z], [0, 0, 1]),
    joint('tilt_motor_mount', 'fixed', 'yoke', 'tilt_motor', [0, -52, Z], [0, 0, 1]),
    ...(geared ? [
      joint('tilt_pinion', 'revolute', 'yoke', 'pinion', [PINION_X, -47, Z], [0, -1, 0]),
      joint('tilt_gear_mount', 'fixed', 'cradle', 'tilt_gear', [0, -47, Z], [0, 0, 1]),
      joint('tilt_gearing', 'gear', null, null, [0, 0, 0], [0, 0, 1], { driver_joint_id: 'tilt_pinion', driven_joint_id: 'tilt', ratio: -3, efficiency: 0.9 }),
    ] : []),
  ].filter((j) => (!j.child || has.has(j.child)) && (!j.parent || has.has(j.parent)))
  const act = (id: string, joint_id: string, circuit_ref: string, gear_ratio: number): Assembly['actuators'][number] => ({
    id, joint_id, kind: 'dc_brushed', component_id: 'demo-gearmotor', circuit_ref, control: 'position', gear_ratio, rotor_inertia: null,
    gear_efficiency: gear_ratio > 1 ? 0.9 : 1, torque_speed_curve: [], max_force: null, max_speed: null,
  })
  const full = has.has('tilt_motor')
  return {
    name: 'main', instances, joints,
    actuators: full ? [act('pan_motor', 'pan', 'M1', 1), act('tilt_motor', 'tilt', 'M2', geared ? 3 : 1)] : [],
    loads: full ? [{ id: 'payload', instance_id: 'camera', kind: 'payload', magnitude: Q(0.3, 'kg'), direction: null, point: mm([12, 0, 3]) }] : [],
  }
}
