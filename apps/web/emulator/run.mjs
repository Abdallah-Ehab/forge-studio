// Runs the program of an Arduino Uno or Nano and tells what its pins do. The program only exists inside this
// emulated chip: it can't reach files, the network or this process.
//
// Every line on stdin is a JSON object, and every line on stdout the answer to one.
// First:  { hex, watch: [pin], pause: [pin], max_changes }  (no answer)
// Then:   { until, inputs: [[pin, [[time, volts], ...]], ...] }  go on until this time, with these voltages on the pins
// Answer: { changes: [[time, pin, state]], serial, now }  what is new. state: 0 low, 1 high, 2 input, 3 pull-up
// It stops earlier after max_changes in total, or as soon as a pin in `pause` changes, so that the circuit can answer.
// If `pause` isn't empty, it also stops when any watched pin becomes an input or stops being one.
// Pins count like in Arduino code: 0 to 13, and 14 to 21 for A0 to A7. Voltages go straight from point to point.
import { createInterface } from 'node:readline'
import {
  adcConfig, AVRADC, AVREEPROM, avrInstruction, AVRIOPort, AVRSPI, AVRTimer, AVRTWI, AVRUSART, CPU, EEPROMMemoryBackend,
  portBConfig, portCConfig, portDConfig, spiConfig, timer0Config, timer1Config, timer2Config, twiConfig, usart0Config,
} from 'avr8js'

const HZ = 16e6
const VOLTS = 5
const HIGH = 0.6 * VOLTS // read as high from here
const LOW = 0.3 * VOLTS // and as low from here
const MAX_SERIAL = 20_000
const lines = createInterface({ input: process.stdin })[Symbol.asyncIterator]()
const job = JSON.parse((await lines.next()).value)

const program = new Uint16Array(16384)
const bytes = new Uint8Array(program.buffer)
for (const line of job.hex.split('\n')) {
  if (!line.startsWith(':') || line.slice(7, 9) !== '00') continue
  const count = parseInt(line.slice(1, 3), 16)
  const address = parseInt(line.slice(3, 7), 16)
  for (let i = 0; i < count; i++) bytes[address + i] = parseInt(line.slice(9 + 2 * i, 11 + 2 * i), 16)
}

const cpu = new CPU(program)
for (const config of [timer0Config, timer1Config, timer2Config]) new AVRTimer(cpu, config)
new AVRSPI(cpu, spiConfig, HZ)
new AVRTWI(cpu, twiConfig, HZ)
new AVREEPROM(cpu, new EEPROMMemoryBackend(1024))
const adc = new AVRADC(cpu, adcConfig)
const usart = new AVRUSART(cpu, usart0Config, HZ)
let serial = ''
let printed = 0
usart.onByteTransmit = (byte) => { if (printed++ < MAX_SERIAL) serial += String.fromCharCode(byte) }

const ports = [[portDConfig, 0, 8], [portBConfig, 8, 6], [portCConfig, 14, 6]]
  .map(([config, first, count]) => ({ port: new AVRIOPort(cpu, config), first, count }))
const watched = new Set(job.watch)
const pausing = new Set(job.pause)
let pause = false
let total = 0
const states = new Array(20).fill(2)
let changes = []
for (const { port, first, count } of ports) {
  port.addListener(() => {
    for (let i = 0; i < count; i++) {
      const state = port.pinState(i)
      if (state === states[first + i]) continue
      const turned = state >= 2 || states[first + i] >= 2 // into an input or out of one, which the circuit feels
      states[first + i] = state
      if (!watched.has(first + i)) continue
      changes.push([cpu.cycles / HZ, first + i, state])
      total++
      if (pausing.has(first + i) || (pausing.size && turned)) pause = true
    }
  })
}

/** The digital inputs still to come: [cycle, pin, high]. */
let flips = []
/** Points of the voltage on each analog channel, and where the last reading was found. */
const curves = new Map()

function setPin(pin, high) {
  const found = ports.find((p) => pin >= p.first && pin < p.first + p.count)
  if (found) found.port.setPin(pin - found.first, high)
}

function volts(channel) {
  const curve = curves.get(channel)
  if (!curve) return 0
  const { points } = curve
  const t = cpu.cycles / HZ
  while (curve.at + 1 < points.length && points[curve.at + 1][0] <= t) curve.at++
  const [t0, v0] = points[curve.at]
  const [t1, v1] = points[curve.at + 1] ?? [t0, v0]
  return t1 > t0 ? v0 + (v1 - v0) * Math.min(1, Math.max(0, (t - t0) / (t1 - t0))) : v0
}
for (let channel = 0; channel < 8; channel++) {
  Object.defineProperty(adc.channelValues, channel, { get: () => volts(channel) })
}

/** New voltages replace the old ones from now on. */
function listen(inputs) {
  flips = []
  for (const [pin, points] of inputs) {
    if (!points.length) continue
    if (pin >= 14) curves.set(pin - 14, { points, at: 0 })
    // Between the two limits the chip keeps what it read before.
    let high = points[0][1] >= HIGH
    let now = high
    for (let i = 1; i < points.length; i++) {
      const [t0, v0] = points[i - 1]
      const [t1, v1] = points[i]
      const limit = high ? LOW : HIGH
      if (high ? v1 > limit : v1 < limit) continue
      high = !high
      const cycle = (v1 === v0 ? t1 : t0 + ((limit - v0) / (v1 - v0)) * (t1 - t0)) * HZ
      if (cycle <= cpu.cycles) now = high
      else flips.push([cycle, pin, high])
    }
    setPin(pin, now)
  }
  flips.sort((a, b) => a[0] - b[0])
}

for await (const line of lines) {
  const { until, inputs } = JSON.parse(line)
  listen(inputs)
  const end = until * HZ
  let next = 0
  pause = false
  while (cpu.cycles < end && total < job.max_changes && !pause) {
    while (next < flips.length && cpu.cycles >= flips[next][0]) {
      setPin(flips[next][1], flips[next][2])
      next++
    }
    avrInstruction(cpu)
    cpu.tick()
  }
  process.stdout.write(`${JSON.stringify({ changes, serial, now: Math.min(cpu.cycles, end) / HZ })}\n`)
  changes = []
  serial = ''
}
