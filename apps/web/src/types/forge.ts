// Views import types from here. `./generated` is written by `pnpm gen:types`.
import type { Event, ProposalOption, Quantity, SimFrameBatch } from './generated/forge'

export type * from './generated/forge'

export type Actor = Event['actor']
export type Scalar = ProposalOption['params'][string]
export type Params = Record<string, Scalar>
export type Vec3 = [number, number, number]
export type FrameBatch = SimFrameBatch
export interface Interference { a: string; b: string; volume?: Quantity }
export interface ToolError { code: string; message: string; details?: unknown }
export interface ToolSpec { name: string; title: string; description: string }
