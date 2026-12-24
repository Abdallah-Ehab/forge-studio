// Connects the parts of `devices.mjs` to the I2C, SPI and pins of the emulated board. A part answers only while the circuit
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
  /** Pictures since the last look: [part, time, light, rows in base64, { text, hertz }]. */
  pictures = []
  /** Every address that the code called, with how often. */
  called = {}
  spiBytes = 0
  heldLow = false
  wrongMode = false

  /**
   * `parts`: [{ ref, chip, address, pins: { din, clk, cs }, from, supply: [low, high], clock }], where `from` is the part whose
   * output leads to `din`. Parts with signals of their own have `lines` instead of `pins`: { name: [pin, held] }, where a resistor
   * holds `held` lines high. `supply` is null for parts that need none, and `settings` are for the chip.
   * `outputs` gives the number of each output pin that leads somewhere, and `inputs` the pins of which only the level counts:
   * { name: [pin or null, level without it] }.
   * `states` holds what each pin of the board does, `reads(pin)` what the circuit does to it, and `put(pin, high)` sets what it reads.
   * `told(number, state)` hears of each change of an output: 0 low, 1 high, 2 open.
   */
  constructor({ cpu, hz, twi, spi, states, reads, put, told, parts }) {
    Object.assign(this, { cpu, hz, states, reads, put })
    this.now = () => cpu.cycles / hz
    /** The lines at each pin, and the level that each of these pins has now. */
    this.wires = new Map()
    this.levels = new Map()
    this.parts = parts.map((q) => {
      const chip = new DEVICES[q.chip](this.now, { ...q.settings, ref: q.ref })
      if (q.clock !== undefined && q.clock !== null) chip.clock = q.clock
      const p = { ...q, chip, calls: 0, answers: 0, bytes: 0, bits: 0, waiting: false, last: '', at: -1, epoch: 0, round: 0, known: {}, driven: {} }
      const shown = {}
      chip.output = (name, state) => {
        if (q.outputs?.[name] === undefined || (shown[name] ?? 2) === state) return
        shown[name] = state
        told(q.outputs[name], state)
      }
      chip.at = (time, act) => this.later(time, p, act)
      if (q.lines) this.wire(p)
      return p
    })
    this.onI2c = this.parts.filter((p) => p.address !== undefined && p.address !== null)
    this.onSpi = this.parts.filter((p) => p.pins)
    for (const p of this.onSpi) p.previous = this.onSpi.find((q) => q.ref === p.from)
    for (const p of this.parts) p.chip.next = this.parts.find((q) => q.lines && q.from === p.ref)?.chip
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
      if (!free || !p.chip.powered || p.chip.deaf) continue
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

  // --- Signals of their own ---

  wire(p) {
    for (const [line, [pin, held]] of Object.entries(p.lines)) this.wires.set(pin, [...(this.wires.get(pin) ?? []), { p, line, held }])
    p.chip.drive = (line, level) => {
      p.driven[line] = level
      if (p.lines[line]) this.settle(p.lines[line][0])
    }
    p.chip.tie = (lines) => {
      const old = p.tied
      const pins = lines?.map((line) => p.lines[line]?.[0])
      p.tied = pins?.every((pin) => pin !== undefined) ? pins : null
      for (const pin of [...(old ?? []), ...(p.tied ?? [])]) this.settle(pin)
    }
  }
  /** Do something for a part at this time, if its power hasn't gone off by then. */
  later(time, p, act) {
    const { epoch } = p
    this.cpu.addClockEvent(() => { if (epoch === p.epoch) { act(); this.look(p) } }, Math.max(1, Math.round((time - this.now()) * this.hz)))
  }
  /** Whether parts with signals of their own decide what this pin reads. */
  owns(pin) { return this.wires.has(pin) }

  /** The level of a wire. Low wins. If nobody drives it, a resistor holds it high, or the rest of the circuit decides. */
  levelOf(pin) {
    const pins = new Set([pin])
    for (const p of this.parts) if (p.tied?.includes(pin)) for (const other of p.tied) pins.add(other)
    let [low, high, held] = [false, false, false]
    for (const at of pins) {
      low ||= this.states[at] === 0
      high ||= this.states[at] === 1
      held ||= this.states[at] === 3
      for (const w of this.wires.get(at) ?? []) {
        if (!w.p.chip.powered) continue
        const level = w.p.driven[w.line]
        low ||= level === 0
        high ||= level === 1
        held ||= w.held
      }
    }
    return low ? false : high || held || this.reads(pin)
  }
  settle(pin) {
    const level = this.levelOf(pin)
    if (this.levels.get(pin) === level) return
    this.levels.set(pin, level)
    this.put(pin, level)
    for (const { p, line } of this.wires.get(pin) ?? []) {
      if (this.levels.get(pin) !== level) return // a part has answered already
      if (!p.chip.powered) continue
      p.chip.level(line, level)
      this.look(p)
    }
  }
  settleWith(pin) {
    this.settle(pin)
    for (const p of this.parts) if (p.tied?.includes(pin)) for (const other of p.tied) this.settle(other)
  }

  /** A pin of the board now does something else. */
  moved(pin, state, before) {
    if (this.wires.has(pin)) this.settleWith(pin)
    for (const p of this.parts) for (const [name, [from]] of Object.entries(p.inputs ?? {})) if (from === pin) this.hear(p, name)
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

  /** Tell a part the level of one of its `inputs`. If the board lets go, a wire or a resistor decides. */
  hear(p, name) {
    const [pin, rest] = p.inputs[name]
    const state = pin === null ? 2 : this.states[pin]
    const high = state === 2 ? rest : state > 0
    if (p.chip.inputs[name] === high) return
    p.chip.inputs[name] = high
    if (p.chip.powered) p.chip.input(name)
  }

  // --- Power, measured values and pictures ---

  /** New voltages and values, from now on. Returns what happens later, as [time, action]. */
  listen(supplies, values) {
    const later = []
    for (const p of this.parts) {
      const set = values.find(([ref]) => ref === p.ref)?.[1]
      if (set) p.chip.values = set
      if (!p.supply) this.power(p, true)
      const points = supplies.find(([ref]) => ref === p.ref)?.[1]
      if (points && p.supply) {
        let now = false
        for (const [t, on] of within(points, ...p.supply)) {
          if (t <= this.now() + 1e-9) now = on
          else later.push([t, () => this.power(p, on)])
        }
        this.power(p, now)
      }
      if (set && p.lines) this.follow(p, set, later)
    }
    for (const pin of this.wires.keys()) this.settle(pin)
    return later
  }
  /** Tell a part when its values change: now, or later in the run. New ones replace all that were to come. */
  follow(p, set, later) {
    const round = ++p.round
    const tell = (name) => {
      const value = p.chip.value(name)
      if (p.known[name] === value || !p.chip.powered) return
      p.known[name] = value
      p.chip.moved(name)
    }
    for (const [name, points] of Object.entries(set)) {
      tell(name)
      for (const [t] of points) if (t > this.now()) later.push([t, () => { if (round === p.round) tell(name) }])
    }
  }
  power(p, on) {
    if (on !== p.chip.powered) {
      p.epoch++
      p.driven = {}
      p.tied = null
      p.known = Object.fromEntries(Object.keys(p.chip.values).map((name) => [name, p.chip.value(name)])) // `reset` looks at them
      for (const name of Object.keys(p.inputs ?? {})) this.hear(p, name)
      p.chip.setPower(on)
      if (!on) for (const name of Object.keys(p.outputs ?? {})) p.chip.output(name, 2)
      if (p.lines) for (const [pin] of Object.values(p.lines)) this.settle(pin)
    }
    this.look(p)
  }

  /** Take a picture if there may be a new one, but not too often. */
  look(p) {
    if (!p.chip.size || !p.chip.changed || p.waiting) return
    const wait = p.at + (p.chip.pace ?? PICTURE_S) - this.now()
    if (p.at < 0 || wait <= 0) return this.take(p)
    p.waiting = true
    this.cpu.addClockEvent(() => { p.waiting = false; if (p.chip.changed) this.take(p) }, Math.ceil(wait * this.hz))
  }
  take(p) {
    p.chip.changed = false
    p.at = this.now() // also if nothing is new, because drawing takes time
    const { light, rows, text, hertz } = p.chip.picture()
    const dots = light ? Buffer.from(rows).toString('base64') : ''
    const more = { ...(text ? { text } : {}), ...(hertz ? { hertz } : {}) }
    const now = `${light} ${dots} ${JSON.stringify(more)}`
    if (!light && !p.last) { p.at = -1; return } // never shown anything yet
    if (now === p.last) return
    p.last = now
    this.pictures.push([p.ref, p.at, light, dots, more])
  }

  report() {
    for (const p of this.parts) if (p.chip.changed && p.chip.size) this.take(p)
    const pictures = this.pictures
    this.pictures = []
    return {
      pictures, called: this.called, spi_bytes: this.spiBytes, held_low: this.heldLow, wrong_mode: this.wrongMode,
      parts: this.parts.map((p) => (p.lines
        ? { ref: p.ref, calls: p.chip.calls, answers: p.chip.answers, bytes: 0, powered: p.chip.powered, remarks: p.chip.powered ? p.chip.remarks() : [] }
        : { ref: p.ref, calls: p.calls, answers: p.answers, bytes: p.bytes, remarks: p.answers ? p.chip.remarks() : [] })),
    }
  }
}
