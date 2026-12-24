// Connects the parts of `devices.mjs` to the I2C, SPI and pins of the emulated chip. A part answers only while the circuit
// gives it power, and only on the pins that the circuit connects it to. Everything takes the time it takes on the wires.
import { DEVICES } from './devices.mjs'

const [SDA, SCL, MOSI, SCK] = [18, 19, 11, 13]
const PICTURE_S = 0.04 // the shortest time between two pictures of a display

/** Whether a voltage curve lies between two limits, as moments at which that changes. The first one holds from the start. */
function within(points, low, high) {
  const out = []
  for (const [t, v] of points) {
    const inside = v >= low && v <= high
    if (!out.length || out.at(-1)[1] !== inside) out.push([t, inside])
  }
  return out
}

export class Buses {
  /** Pictures since the last look: [part, time, light, rows in base64]. */
  pictures = []
  /** Every address that the code called, with how often. */
  called = {}
  spiBytes = 0
  heldLow = false
  wrongMode = false

  /**
   * `parts`: [{ ref, chip, address, pins: { din, clk, cs }, from, supply: [low, high], clock }], where `from` is the part whose
   * output leads to `din`. `states` holds what each pin of the board does, and `reads(pin)` what it reads.
   */
  constructor({ cpu, hz, twi, spi, states, reads, parts }) {
    Object.assign(this, { cpu, hz, states, reads })
    this.now = () => cpu.cycles / hz
    this.parts = parts.map((p) => {
      const chip = new DEVICES[p.chip](this.now)
      if (p.clock !== undefined && p.clock !== null) chip.clock = p.clock
      return { ...p, chip, calls: 0, answers: 0, bytes: 0, bits: 0, waiting: false, last: '', at: -1 }
    })
    this.onI2c = this.parts.filter((p) => p.address !== undefined && p.address !== null)
    this.onSpi = this.parts.filter((p) => p.pins)
    for (const p of this.onSpi) p.previous = this.onSpi.find((q) => q.ref === p.from)
    this.open = []
    this.connectTwi(twi)
    this.connectSpi(spi)
  }

  // --- I2C ---

  connectTwi(twi) {
    // One byte takes nine clocks: eight bits and the acknowledgement.
    const after = (clocks, act) => this.cpu.addClockEvent(act, Math.round((clocks * this.hz) / twi.sclFrequency))
    const close = () => { for (const p of this.open) p.chip.end(); this.open = [] }
    twi.eventHandler = {
      start: () => after(1, () => { close(); twi.completeStart() }),
      stop: () => after(1, () => { close(); twi.completeStop() }),
      connectToSlave: (address, writing) => after(9, () => twi.completeConnect(this.call(address, !writing))),
      writeByte: (byte) => after(9, () => {
        let heard = false
        for (const p of this.open) if (p.chip.powered) { heard = p.chip.write(byte) || heard; p.bytes++; this.look(p) }
        twi.completeWrite(heard)
      }),
      // If two parts answer, a zero of either one wins.
      readByte: () => after(9, () => twi.completeRead(this.open.reduce((byte, p) => { p.bytes++; return byte & (p.chip.powered ? p.chip.read() : 0xff) }, 0xff))),
    }
  }

  call(address, reading) {
    this.called[address] = (this.called[address] ?? 0) + 1
    // Both lines have to be high when nobody talks. Otherwise the circuit holds one down, and nothing can work.
    const free = this.reads(SDA) && this.reads(SCL)
    this.heldLow ||= !free
    this.open = []
    for (const p of this.onI2c) {
      if (p.address !== address) continue
      p.calls++
      if (!free || !p.chip.powered) continue
      p.answers++
      p.chip.begin(reading)
      this.open.push(p)
    }
    return this.open.length > 0
  }

  // --- SPI, by the chip's own hardware or by code that moves the pins ---

  connectSpi(spi) {
    spi.onByte = (byte) => {
      if (!spi.isMaster) return
      this.cpu.addClockEvent(() => {
        this.spiBytes++
        const group = this.onSpi.filter((p) => p.pins.clk === SCK)
        if (group.length && this.states[SCK] < 2 && this.states[MOSI] < 2) {
          if (spi.spiMode === 1 || spi.spiMode === 2) this.wrongMode = true
          else for (let i = 0; i < 8; i++) this.clock(group, (byte >> (spi.dataOrder === 'lsbFirst' ? i : 7 - i)) & 1)
        }
        spi.completeTransfer(0) // nothing here talks back
      }, spi.transferCycles)
    }
  }

  /** One rising edge of the clock. `mosi` is the bit from the SPI hardware, if that sends it. */
  clock(group, mosi) {
    const bits = group.map((p) => (p.previous ? p.previous.chip.out ?? 0 : p.pins.din === MOSI && mosi !== undefined ? mosi : this.states[p.pins.din] & 1))
    group.forEach((p, i) => { if (p.chip.powered) { p.chip.shift(bits[i]); p.bits++ } })
  }

  /** A pin of the board now does something else. */
  moved(pin, state, before) {
    if (state === before || (state >= 2 && before >= 2)) return
    if (state === 1) {
      const group = this.onSpi.filter((p) => p.pins.clk === pin)
      if (group.length) this.clock(group)
    }
    for (const p of this.onSpi) {
      if (p.pins.cs !== pin || !p.chip.powered) continue
      if (state === 1) { p.answers += p.bits > 0; p.bytes += p.bits / 8; p.bits = 0 }
      p.chip.select(state === 1)
      this.look(p)
    }
  }

  // --- Power, measured values and pictures ---

  /** New voltages and values, from now on. Returns what happens later, as [time, action]. */
  listen(supplies, values) {
    const later = []
    for (const p of this.parts) {
      const points = supplies.find(([ref]) => ref === p.ref)?.[1]
      if (points) {
        let now = false
        for (const [t, on] of within(points, ...p.supply)) {
          if (t <= this.now() + 1e-9) now = on
          else later.push([t, () => this.power(p, on)])
        }
        this.power(p, now)
      }
      const set = values.find(([ref]) => ref === p.ref)?.[1]
      if (set) p.chip.values = set
    }
    return later
  }
  power(p, on) { p.chip.setPower(on); this.look(p) }

  /** Take a picture if there may be a new one, but not too often. */
  look(p) {
    if (!p.chip.size || !p.chip.changed || p.waiting) return
    const wait = p.at + PICTURE_S - this.now()
    if (p.at < 0 || wait <= 0) return this.take(p)
    p.waiting = true
    this.cpu.addClockEvent(() => { p.waiting = false; if (p.chip.changed) this.take(p) }, Math.ceil(wait * this.hz))
  }
  take(p) {
    p.chip.changed = false
    p.at = this.now() // also if nothing is new, because drawing takes time
    const { light, rows } = p.chip.picture()
    const text = light ? Buffer.from(rows).toString('base64') : ''
    if (`${light} ${text}` === p.last || (!light && !p.last)) return
    p.last = `${light} ${text}`
    this.pictures.push([p.ref, p.at, light, text])
  }

  report() {
    for (const p of this.parts) if (p.chip.changed && p.chip.size) this.take(p)
    const pictures = this.pictures
    this.pictures = []
    return {
      pictures, called: this.called, spi_bytes: this.spiBytes, held_low: this.heldLow, wrong_mode: this.wrongMode,
      parts: this.parts.map((p) => ({ ref: p.ref, calls: p.calls, answers: p.answers, bytes: p.bytes, remarks: p.answers ? p.chip.remarks() : [] })),
    }
  }
}
