// Views import types from here. `./generated` is written by `pnpm gen:types`.
import type { Event, ProposalOption, Quantity, QuantityVec3, SimFrameBatch } from './generated/forge'

export type * from './generated/forge'

export type Actor = Event['actor']
export type Scalar = ProposalOption['params'][string]
export type Params = Record<string, Scalar>
export type Vec3 = [number, number, number]
export type FrameBatch = SimFrameBatch
/** Two instances that overlap, from the result of `assembly_check_interference`. */
export interface Interference {
  a: string; b: string; volume: Quantity
  /** In the assembly frame, in the pose where they overlap most. */
  center: QuantityVec3
  /** That pose, as joint positions. Empty means home. */
  joint_positions: Record<string, Quantity>
}
export interface ToolError { code: string; message: string; details?: unknown }
export interface ToolSpec { name: string; title: string; description: string }
