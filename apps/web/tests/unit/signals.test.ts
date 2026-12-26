// @ts-nocheck: the emulator is plain JavaScript for Node
import { describe, expect, test } from 'vitest'
import { Buses } from '../../emulator/buses.mjs'
import { DEVICES } from '../../emulator/devices.mjs'
import { columnsOf, letterOf } from '../../emulator/font.mjs'

const US = 1e-6
/** Parts on the pins of a board without a program: the test moves the pins and the time. */
function board(parts, values = []) {
  const HZ = 16e6
  const events = []
  const cpu = { cycles: 0, addClockEvent: (act, wait) => { events.push([cpu.cycles + wait, act]) } }
  const states = new Array(20).fill(2)
  const reads = {}
  const log = []
  const buses = new Buses({ cpu, hz: HZ, twi: { sclFrequency: 1e5 }, spi: {}, states, reads: () => false, put: (pin, high) => { reads[pin] = high; log.push([cpu.cycles / HZ, pin, high]) },
    parts: parts.map((p) => ({ supply: null, settings: {}, ...p })) })
  buses.listen([], values)
  const wait = (us) => {
    const end = cpu.cycles + us * 16
    for (;;) {
      events.sort((a, b) => a[0] - b[0])
      if (!events.length || events[0][0] > end) break
      const [t, act] = events.shift()
      cpu.cycles = Math.max(cpu.cycles, t)
      act()
    }
    cpu.cycles = end
  }
  const pin = (n, state) => { const before = states[n]; states[n] = state; buses.moved(n, state, before) }
  return { buses, wait, pin, reads, log, set: (ref, v) => buses.listen([], [[ref, Object.fromEntries(Object.entries(v).map(([k, x]) => [k, [[cpu.cycles / HZ, x]]]))]]) }
}
/** How long pin `n` stayed at each level, in us. */
const lengths = (log, n) => { const mine = log.filter((x) => x[1] === n); return mine.slice(1).map((x, i) => [mine[i][2] ? 1 : 0, Math.round((x[0] - mine[i][0]) / US)]) }

test('the echo of the HC-SR04 is 58 us long for each cm', () => {
  const b = board([{ ref: 'U2', chip: 'hcsr04', lines: { trig: [9, false], echo: [10, false] } }], [['U2', { distance: [[0, 100]] }]])
  b.pin(9, 0); b.wait(100); b.pin(9, 1); b.wait(10); b.pin(9, 0); b.wait(20_000)
  expect(lengths(b.log, 10).at(-1)).toEqual([1, 5800])
  b.pin(9, 1); b.wait(3); b.pin(9, 0); b.wait(20_000)
  expect(b.buses.report().parts[0]).toMatchObject({ calls: 1, answers: 1, remarks: ['1 pulses at TRIG were shorter than 10 us, so it ignored them.'] })
})

test('a DHT22 sends 40 bits with the right check byte, also below zero', () => {
  const b = board([{ ref: 'U2', chip: 'dht22', lines: { data: [2, true] } }], [['U2', { temperature: [[0, -10.1]], humidity: [[0, 65.2]] }]])
  b.pin(2, 0); b.wait(1500); b.pin(2, 2); b.wait(6000)
  const highs = lengths(b.log, 2).filter(([level, us]) => level === 1 && us < 100).map(([, us]) => us).slice(1) // it was high from the start
  expect(highs[0]).toBe(30) // before its answer
  expect(highs[1]).toBe(80)
  const bytes = [0, 1, 2, 3, 4].map((i) => highs.slice(2 + 8 * i, 10 + 8 * i).reduce((sum, us) => sum * 2 + (us > 45 ? 1 : 0), 0))
  expect(bytes).toEqual([0x02, 0x8c, 0x80, 0x65, 0x73]) // the example of the datasheet
})

test('a pressed key connects its row and its column in both directions', () => {
  const lines = { r1: [2, false], r2: [3, false], c1: [6, false], c3: [8, false] }
  const b = board([{ ref: 'KP1', chip: 'keypad', lines }], [['KP1', { key: [[0, '']] }]])
  b.pin(3, 0); b.pin(8, 3); b.pin(6, 3)
  expect([b.reads[8], b.reads[6]]).toEqual([true, true])
  b.set('KP1', { key: '6' }) // row 2, column 3
  expect([b.reads[8], b.reads[6]]).toEqual([false, true])
  b.pin(3, 2)
  expect(b.reads[8]).toBe(true)
  b.pin(8, 0); b.pin(3, 3)
  expect(b.reads[3]).toBe(false)
  b.set('KP1', { key: '' })
  expect(b.reads[3]).toBe(true)
})

test('a WS2812 takes green first, and passes on what is too much', () => {
  const b = board([{ ref: 'DS1', chip: 'ws2812', lines: { din: [6, false] }, settings: { pixels: 1 } }, { ref: 'DS2', chip: 'ws2812', lines: {}, from: 'DS1', settings: { pixels: 1 } }])
  b.pin(6, 0)
  for (const byte of [0x10, 0x20, 0x30, 1, 2, 3]) for (let i = 7; i >= 0; i--) { const one = (byte >> i) & 1; b.pin(6, 1); b.wait(one ? 0.8 : 0.4); b.pin(6, 0); b.wait(one ? 0.45 : 0.85) }
  b.wait(20)
  expect(b.buses.report().pictures).toEqual([])
  b.wait(50_000)
  const shown = b.buses.report().pictures.map(([ref, , , rows]) => [ref, [...Buffer.from(rows, 'base64')]])
  expect(shown).toEqual([['DS1', [0x20, 0x10, 0x30]], ['DS2', [2, 1, 3]]])
})

test('the encoder turns click by click to where the slider is', () => {
  const b = board([{ ref: 'EN1', chip: 'encoder', lines: { clk: [2, true], dt: [3, true], sw: [4, false] } }], [['EN1', { position: [[0, 5]], pressed: [[0, false]] }]])
  b.wait(50_000)
  expect(b.log.filter(([, , high]) => !high)).toEqual([[0, 4, false]]) // it starts at 5 without turning
  b.set('EN1', { position: 7, pressed: true })
  b.wait(100_000)
  const falls = b.log.filter(([t, , high]) => t > 0.04 && !high).map(([, pin]) => pin)
  expect(falls).toEqual([2, 3, 2, 3]) // CLK first
})

describe('the LCD', () => {
  const lcd = () => {
    const time = { s: 1 }
    const c = new DEVICES.lcd1602(() => time.s)
    c.setPower(true)
    time.s += 0.05
    const half = (bits, rs) => { c.write((bits & 0xf0) | 12 | rs); c.write((bits & 0xf0) | 8 | rs); time.s += 0.0001 }
    const send = (byte, rs = 0) => { half(byte, rs); half(byte << 4, rs); if (byte < 4 && !rs) time.s += 0.002 }
    for (let i = 0; i < 3; i++) half(0x30, 0)
    half(0x20, 0)
    for (const x of [0x28, 0x0c, 0x06, 0x01]) send(x)
    return { c, send, time, type: (text) => { for (const x of text) send(x.charCodeAt(0), 1) } }
  }
  test('writes on two lines, scrolls and clears', () => {
    const { c, send, type } = lcd()
    type('Hello')
    send(0xc0 + 3)
    type('there')
    expect(c.picture().text).toBe('Hello\n   there')
    send(0x18)
    expect(c.picture().text).toBe('ello\n  there')
    send(0x01)
    expect(c.picture().text).toBe('')
    expect(c.remarks()).toEqual([])
  })
  test('shows letters of the user, and dots at the right place', () => {
    const { c, send } = lcd()
    send(0x40 + 8)
    for (const row of [0x1f, 0x11, 0x11, 0x11, 0x11, 0x11, 0x11, 0x1f]) send(row, 1)
    send(0x80 + 15)
    send(1, 1)
    const { rows } = c.picture()
    const dot = (x, y) => (rows[y * 12 + (x >> 3)] >> (7 - (x & 7))) & 1
    expect([dot(89, 0), dot(90, 0), dot(94, 0), dot(95, 0), dot(91, 1), dot(94, 7)]).toEqual([0, 1, 1, 0, 0, 1])
  })
  test('its letters are as high as those of the datasheet', () => {
    const drawn = [...'A7'].map((x) => [0, 1, 2, 3, 4, 5, 6].map((y) => columnsOf(x.charCodeAt(0)).map((c) => ((c >> y) & 1 ? '#' : '.')).join('')))
    expect(drawn[0]).toEqual(['.###.', '#...#', '#...#', '#...#', '#####', '#...#', '#...#'])
    expect(drawn[1]).toEqual(['#####', '....#', '...#.', '..#..', '.#...', '.#...', '.#...'])
    expect([0x5c, 0x7e, 0xdf, 0x41].map(letterOf)).toEqual(['¥', '→', '°', 'A'])
  })
})

test('a radio receiver tells its channels as the time between rising edges', () => {
  const values = { roll: 0, pitch: 100, throttle: 25, yaw: -100, switch_a: 100, knob: 0 }
  const b = board([{ ref: 'U4', chip: 'ppmreceiver', lines: { ppm: [2, false] } }], [['U4', Object.fromEntries(Object.entries(values).map(([k, v]) => [k, [[0, v]]]))]])
  b.wait(60_000)
  const rises = b.log.filter(([, pin, high]) => pin === 2 && high).map(([t]) => t / US)
  const between = rises.slice(1).map((t, i) => Math.round(t - rises[i]))
  const pause = between.findIndex((us) => us > 3000)
  const frame = between.slice(pause + 1, pause + 9)
  expect(frame).toEqual([1500, 2000, 1250, 1000, 2000, 1000, 1500, 1500])
  expect(between[pause + 9]).toBe(22_500 - frame.reduce((a, x) => a + x, 0))
  expect(lengths(b.log, 2).filter(([level]) => level === 0).every(([, us]) => us === 300)).toBe(true)
})
