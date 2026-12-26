// Loose things on the table that a machine can push, hold and lift, from `machine_get`.
import { Box3, Matrix4, Quaternion, Vector3 } from 'three'
import type { Quantity } from '@/types/forge'
import type { RunFrames } from './frames'
import { toBase } from './units'

export interface Thing {
  id: string; shape: 'box' | 'ball' | 'can'; width: Quantity; depth: Quantity | null; height: Quantity | null
  mass: Quantity; x: Quantity; y: Quantity; above: Quantity; turned: Quantity; grip: number
}
export const THINGS_BACK = 'things:restart'
export const MOST_THINGS = 12

/** Along x, along y and upwards, in m. */
export function sizeOf(t: Thing): { wide: number; deep: number; high: number } {
  const wide = toBase(t.width)
  return { wide, deep: t.shape === 'box' && t.depth ? toBase(t.depth) : wide, high: t.shape !== 'ball' && t.height ? toBase(t.height) : wide }
}

/** Where it stands at first, in the scene, where y is up. */
export function firstPlace(t: Thing, table: number): Matrix4 {
  return new Matrix4().makeRotationY(toBase(t.turned)).setPosition(toBase(t.x), table + toBase(t.above) + sizeOf(t).high / 2, -toBase(t.y))
}

/** Where a run has it at a time, or null if the run doesn't know it. */
export function placeAt(run: RunFrames | null, id: string, t: number): Matrix4 | null {
  if (!run?.count || !run.index.has(`thing:${id}(x)`)) return null
  const [x, y, z, w, a, b, c] = ['x', 'y', 'z', 'qw', 'qx', 'qy', 'qz'].map((k) => run.value(`thing:${id}(${k})`, t)) as [number, number, number, number, number, number, number]
  if (![x, y, z, w, a, b, c].every(Number.isFinite)) return null
  return new Matrix4().compose(new Vector3(x, z, -y), new Quaternion(a, c, -b, w).normalize(), new Vector3(1, 1, 1))
}

/** The machine and everything beside it. */
export function withThings(machine: Box3, things: Thing[], table: number): Box3 {
  const all = machine.clone()
  for (const t of things) {
    const { wide, deep, high } = sizeOf(t)
    all.union(new Box3(new Vector3(-wide / 2, -high / 2, -deep / 2), new Vector3(wide / 2, high / 2, deep / 2)).applyMatrix4(firstPlace(t, table)))
  }
  return all
}

/** The first of block1, block2… that is free. */
export function freeId(shape: Thing['shape'], things: Thing[]): string {
  const word = shape === 'box' ? 'block' : shape
  let n = 1
  while (things.some((t) => t.id === `${word}${n}`)) n++
  return `${word}${n}`
}
