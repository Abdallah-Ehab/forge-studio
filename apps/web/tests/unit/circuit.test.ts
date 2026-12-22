import { expect, it } from 'vitest'
import { dotVelocity, FlowModel } from '@/lib/flow'
import { RunFrames } from '@/lib/frames'
import { autoPlace, layoutCircuit, pieceTerms, type Route } from '@/lib/graph'
import { capacitor, components, nets } from '@/mocks/session'
import { simulateCircuit } from '@/mocks/sims'
import type { Circuit } from '@/types/forge'

const circuit: Circuit = {
  name: 'main', rails: [], subcircuits: [], components: [...components, capacitor],
  nets: nets.map((n) => (n.name === '+5V' ? { ...n, pins: [...n.pins, { ref: 'C1', pin: '1' }] } : n.name === 'GND' ? { ...n, pins: [...n.pins, { ref: 'C1', pin: '2' }] } : n)),
}
const layout = layoutCircuit(circuit)
const key = (p: { x: number; y: number }) => `${p.x},${p.y}`
const run = (() => {
  const { batches } = simulateCircuit('s', 0.0047)
  const r = new RunFrames('s', 'spice_tran', batches[0]!.channels, 0, batches[0]!.dt)
  for (const b of batches) r.append(b)
  return r
})()

/** Every pin of the net is reachable through the drawn pieces. */
function connected(r: Route): boolean {
  const seen = new Set([key(r.pins[0]!)])
  for (let n = 0; n <= r.pieces.length; n++) for (const p of r.pieces) if (seen.has(key(p.a)) || seen.has(key(p.b))) { seen.add(key(p.a)); seen.add(key(p.b)) }
  return r.pins.every((p) => seen.has(key(p)))
}

it('routes every net with straight wires that reach all its pins and avoid components', () => {
  for (const r of layout.routes.filter((x) => !x.ground)) {
    expect(connected(r), r.net.name).toBe(true)
    for (const { a, b } of r.pieces) {
      expect(a.x === b.x || a.y === b.y).toBe(true)
      for (const p of layout.placed) {
        const inside = Math.max(a.x, b.x) > p.box.x0 && Math.min(a.x, b.x) < p.box.x1 && Math.max(a.y, b.y) > p.box.y0 && Math.min(a.y, b.y) < p.box.y1
        expect(inside, `${r.net.name} crosses ${p.c.ref}`).toBe(false)
      }
    }
  }
})

it('gives each wire piece the current that really flows there', () => {
  const model = new FlowModel(layout, run)
  expect(model.unknown).toBe(0)
  const t = 0.06
  layout.routes.forEach((r, n) => {
    if (r.ground) return
    // At every point of the net, current in equals current out, counting the pins there.
    const sum = new Map<string, number>()
    const add = (k: string, v: number) => sum.set(k, (sum.get(k) ?? 0) + v)
    for (const p of model.nets[n]!.pieces) { const i = model.current(p, t); add(key(p.piece.a), -i); add(key(p.piece.b), i) }
    for (const p of r.pins) add(key(p), -run.value(run.index.has(`I(${p.ref}.${p.pin})`) ? `I(${p.ref}.${p.pin})` : `I(${p.ref})`, t) * (!run.index.has(`I(${p.ref}.${p.pin})`) && layout.byRef.get(p.ref)!.c.pins[0]!.id !== p.pin ? -1 : 1))
    for (const [k, v] of sum) expect(Math.abs(v), `${r.net.name} at ${k}`).toBeLessThan(1e-6)
  })
})

it('reverses the dots when the motor reverses, with speed proportional to current', () => {
  const model = new FlowModel(layout, run)
  const n = layout.routes.findIndex((r) => r.net.name === 'PAN_A')
  const piece = model.nets[n]!.pieces[0]!
  const before = dotVelocity(model.current(piece, 0.08), 1)
  const after = dotVelocity(model.current(piece, 0.13), 1)
  expect(before * after).toBeLessThan(0)
  expect(dotVelocity(0.2, 1)).toBeCloseTo(2 * dotVelocity(0.1, 1), 9)
  expect(dotVelocity(-0.2, 1)).toBeCloseTo(-dotVelocity(0.2, 1), 9)
  expect(dotVelocity(NaN, 1)).toBe(0)
})

it('admits when current data is missing instead of guessing', () => {
  const r = layout.routes.find((x) => x.net.name === '+5V')!
  const has = (ch: string) => run.index.has(ch) && !ch.startsWith('I(U1') && !ch.startsWith('I(U2')
  const terms = r.pieces.map((p) => pieceTerms(r, p, layout.byRef, has))
  expect(terms.some((t) => t === null)).toBe(true)
  // One unknown pin can still be worked out from the others.
  const one = (ch: string) => run.index.has(ch) && !ch.startsWith('I(U2')
  expect(r.pieces.every((p) => pieceTerms(r, p, layout.byRef, one) !== null)).toBe(true)
})

it('computes power: motors take it, the supply gives it', () => {
  const model = new FlowModel(layout, run)
  const at = (ref: string) => { const p = layout.byRef.get(ref)!; return model.power(model.parts.find((q) => q.x === p.x && q.y === p.y)!, 0.06) }
  expect(at('M1')).toBeGreaterThan(0.1)
  expect(at('J1')).toBeLessThan(0)
})

it('places a circuit without hints so that nothing overlaps', async () => {
  const bare = { ...circuit, components: circuit.components.map((c) => ({ ...c, position: null })) }
  const l = layoutCircuit(bare, await autoPlace(bare))
  for (const a of l.placed) for (const b of l.placed) {
    if (a !== b) expect(a.box.x1 < b.box.x0 || b.box.x1 < a.box.x0 || a.box.y1 < b.box.y0 || b.box.y1 < a.box.y0, `${a.c.ref} ${b.c.ref}`).toBe(true)
  }
  expect(l.routes.filter((r) => !r.ground).every(connected)).toBe(true)
})
