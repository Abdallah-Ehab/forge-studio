import { writeFileSync } from 'node:fs'
import { expect, it } from 'vitest'
import { components, nets } from '@/mocks/session'
import { MockServer } from '@/mocks/server'
import { simulateCircuit, simulateMotion } from '@/mocks/sims'

it('records a complete session with increasing seq', () => {
  const s = new MockServer({ until: 'end' })
  expect(s.log.map((e) => e.seq)).toEqual(s.log.map((_, i) => i + 1))
  expect(s.log.filter((e) => e.type === 'gate.decided')).toHaveLength(4)
  // MOCK_DUMP=file writes the log, so it can be checked against forge_core's validate_payload.
  if (process.env.MOCK_DUMP) writeFileSync(process.env.MOCK_DUMP, s.log.map((e) => JSON.stringify(e)).join('\n'))
})

it('keeps every frame batch under 64 KiB', () => {
  for (const b of [...simulateCircuit('a', 0.0047).batches, ...simulateMotion('b', 3).batches]) {
    expect(b.frames.length).toBeLessThan(64 * 1024)
  }
})

it('obeys the current law at every part with pin channels, and at every net', () => {
  const { rows } = simulateCircuit('a', 0)
  const into = (row: Record<string, number>, ref: string, pin: string) => {
    const c = components.find((x) => x.ref === ref)!
    return row[`I(${ref}.${pin})`] ?? (c.pins[0]!.id === pin ? 1 : -1) * row[`I(${ref})`]!
  }
  for (const row of rows.filter((_, i) => i % 40 === 0)) {
    for (const c of components.filter((x) => x.pins.length > 2)) {
      expect(c.pins.reduce((a, p) => a + into(row, c.ref, p.id), 0)).toBeCloseTo(0, 6)
      expect(row[`I(${c.ref})`]).toBeCloseTo(into(row, c.ref, c.pins[0]!.id), 9)
    }
    for (const n of nets) expect(n.pins.reduce((a, p) => a + into(row, p.ref, p.pin), 0)).toBeCloseTo(0, 6)
  }
})

it('tells the intended story: supply dip and stall, each fixed', () => {
  const before = simulateCircuit('a', 0)
  const after = simulateCircuit('b', 0.0047)
  const direct = simulateMotion('c', 1)
  const geared = simulateMotion('d', 3)
  const s = JSON.stringify({ rail: [before.minRail, after.minRail], peak: after.peakMotor, stall: direct.stallAt, req: [direct.peakReq, geared.peakReq], avail: [direct.avail, geared.avail], tilt: [direct.maxTilt * 57.3, geared.maxTilt * 57.3] })
  expect(before.minRail, s).toBeLessThan(4.75)
  expect(after.minRail, s).toBeGreaterThan(4.75)
  expect(after.peakMotor, s).toBeLessThan(1.5)
  expect(direct.stallAt, s).not.toBeNull()
  expect(direct.maxTilt * 57.3, s).toBeLessThan(44)
  expect(geared.stallAt, s).toBeNull()
  expect(geared.maxTilt * 57.3, s).toBeGreaterThan(44)
})
