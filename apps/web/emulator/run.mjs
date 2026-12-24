// Runs the program of an Arduino Uno or Nano and tells what its pins do. The program only exists inside this
// emulated chip: it can't reach files, the network or this process.
//
// Every line on stdin is a JSON object, and every line on stdout the answer to one.
// First:  { hex, watch: [pin], pause: [pin], quiet: [pin], loud: [pin], parts, max_changes }  (no answer)
// Then:   { until, inputs: [[pin, [[time, volts], ...]], ...], supplies, values, typed }
//         go on until this time, with these voltages on the pins. `supplies` are the voltages across the parts, by part, and
//         `values` what they measure: [[part, { name: [[time, value], ...] }]]. `typed` is text for Serial: [[time, [byte]]]
// Answer: { changes: [[time, pin, state]], serial, unheard, now, parts }  what is new, but `parts` counts from the start.
//         state: 0 low, 1 high, 2 input, 3 pull-up. serial: a character for each byte
// Pins in `quiet` only lead to parts with fast signals. These aren't reported, only levels that last, perhaps late. Of the pins
// in `loud`, which lead to a buzzer, the first pulses are reported too, to show what current they cause.
// The parts are in `devices.mjs`, and `buses.mjs` connects them.
// It stops earlier after max_changes in total, or as soon as a pin in `pause` changes while another of them is an input, so that the circuit can answer.
// If `pause` isn't empty, it also stops when any watched pin becomes an input or stops being one.
// Outputs of chips that the code commands have numbers of their own, from 100. Their changes are always reported.
// Pins count like in Arduino code: 0 to 13, and 14 to 21 for A0 to A7. Voltages go straight from point to point.
import { createInterface } from 'node:readline'
import {
  adcConfig, AVRADC, AVREEPROM, avrInstruction, AVRIOPort, AVRSPI, AVRTimer, AVRTWI, AVRUSART, CPU, EEPROMMemoryBackend,
  portBConfig, portCConfig, portDConfig, spiConfig, timer0Config, timer1Config, timer2Config, twiConfig, usart0Config,
} from 'avr8js'
import { Buses } from './buses.mjs'

const HZ = 16e6
const VOLTS = 5
const HIGH = 0.6 * VOLTS // read as high from here
const LOW = 0.3 * VOLTS // and as low from here
const MAX_SERIAL = 20_000 // characters in each answer
const LASTING_S = 0.05
const FIRST_PULSES = 40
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
const spi = new AVRSPI(cpu, spiConfig, HZ)
const twi = new AVRTWI(cpu, twiConfig, HZ)
new AVREEPROM(cpu, new EEPROMMemoryBackend(1024))
const adc = new AVRADC(cpu, adcConfig)
const usart = new AVRUSART(cpu, usart0Config, HZ)
let serial = ''
let printed = 0
usart.onByteTransmit = (byte) => { if (printed++ < MAX_SERIAL) serial += String.fromCharCode(byte) }

/** Text on its way to the board. Each byte takes its time, and is lost if the code hasn't begun Serial. */
const sent = []
let unheard = 0
function send() {
  while (sent.length && !usart.rxBusy) {
    const byte = sent.shift()
    if (!usart.writeByte(byte)) unheard++
  }
}
usart.onRxComplete = send

const ports = [[portDConfig, 0, 8], [portBConfig, 8, 6], [portCConfig, 14, 6]]
  .map(([config, first, count]) => ({ port: new AVRIOPort(cpu, config), first, count }))
const watched = new Set(job.watch)
const pausing = new Set(job.pause)
const quiet = new Map(job.quiet.map((pin) => [pin, { state: 2, from: 0, told: 2, left: job.loud.includes(pin) ? FIRST_PULSES : 0 }]))
let pause = false
let total = 0
const states = new Array(20).fill(2)
let changes = []
/** What the circuit does to the pins of the board. */
const given = new Map()
const buses = new Buses({
  cpu, hz: HZ, twi, spi, states, reads: (pin) => given.get(pin) ?? false, put, parts: job.parts,
  told: (pin, state) => { changes.push([cpu.cycles / HZ, pin, state]); total++; if (pausing.has(pin) && listening()) pause = true },
})
/** Whether the code may read one of the pins in `pause`. If all of them are outputs, nobody has to wait for the circuit. */
function listening() { return job.pause.some((pin) => states[pin] >= 2) }
for (const { port, first, count } of ports) {
  port.addListener(() => {
    for (let i = 0; i < count; i++) {
      const state = port.pinState(i)
      if (state === states[first + i]) continue
      const before = states[first + i]
      const turned = state >= 2 || before >= 2 // into an input or out of one, which the circuit feels
      states[first + i] = state
      buses.moved(first + i, state, before)
      const calm = quiet.get(first + i)
      if (calm) {
        lasting(first + i, calm)
        Object.assign(calm, { state, from: cpu.cycles / HZ })
        if (calm.left > 0 || (calm.left === 0 && calm.told === 1 && state !== 1)) { // it must not stay on in the circuit
          calm.left--
          calm.told = state
          changes.push([calm.from, first + i, state])
          total++
        }
      }
      if (!watched.has(first + i)) continue
      changes.push([cpu.cycles / HZ, first + i, state])
      total++
      if ((pausing.has(first + i) && listening()) || (pausing.size && turned)) pause = true
    }
  })
}

/** Report the level of a quiet pin once it has lasted. */
function lasting(pin, { state, from, told }) {
  if (state === told || cpu.cycles / HZ - from < LASTING_S) return
  quiet.get(pin).told = state
  changes.push([from, pin, state])
  total++
}

/** Points of the voltage on each analog channel, and where the last reading was found. */
const curves = new Map()

function put(pin, high) {
  const found = ports.find((p) => pin >= p.first && pin < p.first + p.count)
  if (found) found.port.setPin(pin - found.first, high)
}
/** What the circuit does to a pin. */
function setPin(pin, high) {
  given.set(pin, high)
  if (buses.owns(pin)) buses.settle(pin)
  else put(pin, high)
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

/** New voltages replace the old ones from now on. Returns the changes still to come: [cycle, action]. */
function listen(inputs) {
  const coming = []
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
      else {
        const level = high
        coming.push([cycle, () => setPin(pin, level)])
      }
    }
    setPin(pin, now)
  }
  return coming
}

/** Run instructions until this cycle, or until the circuit has to answer. Nearly all time is spent here. */
function forward(until) {
  while (cpu.cycles < until && !pause && total < job.max_changes) {
    avrInstruction(cpu)
    // The same as `cpu.tick()`, which only has something to do in these two cases.
    if (cpu.nextInterrupt >= 0 || (cpu.nextClockEvent !== null && cpu.nextClockEvent.cycles <= cpu.cycles)) cpu.tick()
  }
}

/** Texts still to come, in their order. */
const texts = []
for await (const line of lines) {
  const { until, inputs, supplies, values, typed } = JSON.parse(line)
  texts.push(...typed.map(([t, bytes]) => [t * HZ, () => { texts.shift(); sent.push(...bytes); send() }]))
  const coming = [...listen(inputs), ...buses.listen(supplies, values).map(([t, act]) => [t * HZ, act]), ...texts].sort((a, b) => a[0] - b[0])
  const end = until * HZ
  let next = 0
  pause = false
  while (cpu.cycles < end && total < job.max_changes && !pause) {
    while (next < coming.length && cpu.cycles >= coming[next][0]) coming[next++][1]()
    forward(Math.min(end, coming[next]?.[0] ?? end))
  }
  for (const [pin, calm] of quiet) lasting(pin, calm)
  process.stdout.write(`${JSON.stringify({ changes, serial, unheard, now: Math.min(cpu.cycles, end) / HZ, parts: buses.report() })}\n`)
  changes = []
  serial = ''
  printed = 0
  unheard = 0
}
