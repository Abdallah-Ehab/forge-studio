import { expect, test } from 'vitest'
import { buildTimes } from '@/lib/effects'
import { assemblyOrder } from '@/lib/kinematics'
import type { Assembly } from '@/types/forge'

test('a wire appears after the parts at its ends, and big circuits take no longer', () => {
  const t = buildTimes([{ ref: 'B', x: 9, y: 0 }, { ref: 'A', x: 0, y: 0 }], [{ name: 'N', refs: ['A', 'B'] }])
  expect(t.parts.get('A')).toBe(0)
  expect(t.nets.get('N')!).toBeGreaterThan(t.parts.get('B')!)
  const many = Array.from({ length: 300 }, (_, i) => ({ ref: `R${i}`, x: i, y: 0 }))
  expect(buildTimes(many, [{ name: 'N', refs: ['R299'] }]).total).toBeLessThan(3)
  expect(buildTimes([], []).total).toBeGreaterThan(0)
})

test('what carries others is assembled first, and a loop of joints loses nothing', () => {
  const a = (ids: string[], joints: [string, string][]) => ({
    instances: ids.map((id) => ({ id })), joints: joints.map(([parent, child]) => ({ kind: 'fixed', parent, child })),
  }) as unknown as Assembly
  expect(assemblyOrder(a(['top', 'mid', 'base'], [['mid', 'top'], ['base', 'mid']]))).toEqual(['base', 'mid', 'top'])
  expect(assemblyOrder(a(['x', 'y', 'z'], [['x', 'y'], ['y', 'x']])).sort()).toEqual(['x', 'y', 'z'])
})
