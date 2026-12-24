// The parts that talk to an Arduino over I2C or SPI: one class per chip, by its datasheet, and nothing else.
// They know no circuit and no processor. `buses.mjs` connects them, and calls these methods in the order in which
// it would happen on the wires, so a chip can be used step by step and keeps its state in between.
//
// To add a part: write a class, name it in DEVICES, and add an entry to forge_electronics/devices.py.
//
// Every chip:  setPower(on), value(name) as set for the run, remarks() about how the code uses it
// On I2C:      begin(reading), write(byte) returns whether it's acknowledged, read(), end()
// On SPI:      shift(bit) at each rising clock edge, `out` is the bit it passes on, select(high) for CS
// With pixels: size, picture() -> { light, rows }, and `changed` when there may be a new one

/** What is the same for all of them. `now` gives the time in seconds. */
class Chip {
  powered = false
  changed = false
  /** Points [time, value] of everything it measures. A value stays until the next point. */
  values = {}

  constructor(now) { this.now = now }

  setPower(on) {
    if (on === this.powered) return
    this.powered = on
    if (on) this.reset()
    this.changed = true
  }
  reset() {}
  value(name, at = this.now()) {
    const points = this.values[name] ?? []
    let found = points[0]?.[1] ?? 0
    for (const [t, v] of points) if (t <= at) found = v
    return found
  }
  remarks() { return [] }
}

/** A chip whose first written byte chooses a register. The next bytes go to that one and those after it. */
class RegisterChip extends Chip {
  pointer = 0
  addressed = false
  begin(reading) { this.addressed = !reading }
  write(byte) {
    if (this.addressed) { this.pointer = byte; this.addressed = false }
    else { this.set(this.pointer, byte); this.pointer = this.after(this.pointer) }
    return true
  }
  read() {
    const byte = this.get(this.pointer)
    this.pointer = this.after(this.pointer)
    return byte
  }
  after(register) { return (register + 1) & 0xff }
  end() {}
}

/** How many bytes follow each command of the SSD1306. The others have none. */
const SSD1306_ARGUMENTS = {
  0x20: 1, 0x21: 2, 0x22: 2, 0x26: 6, 0x27: 6, 0x29: 5, 0x2a: 5, 0x81: 1, 0x8d: 1, 0xa3: 2, 0xa8: 1, 0xd3: 1, 0xd5: 1, 0xd9: 1, 0xda: 1, 0xdb: 1,
}

/**
 * OLED controller SSD1306 with a glass of 128x64, as on the usual small modules: their pictures are upright after the
 * commands A1 and C8, and their COM pins need DA 12. Solomon Systech, SSD1306 rev 1.1 with its charge pump note.
 */
class Ssd1306 extends Chip {
  size = [128, 64]

  reset() {
    Object.assign(this, {
      on: false, pump: false, inverse: false, all: false, contrast: 0x7f, start: 0, offset: 0, lines: 64, flipped: false, mirrored: false,
      mode: 2, column: 0, page: 0, firstColumn: 0, columns: [0, 127], pages: [0, 7], comPins: 0x12,
      command: 0, waiting: 0, given: [], control: null, everOn: false, drawn: false, scrolled: false,
    })
    // What is in the memory after switching on is accidental, so a real display shows speckles until the code clears it.
    this.memory = new Uint8Array(1024)
    let seed = 0x2f6e
    for (let i = 0; i < 1024; i++) {
      seed = ((seed >> 1) ^ (-(seed & 1) & 0xb400)) & 0xffff
      this.memory[i] = seed & (seed >> 5)
    }
  }

  begin() { this.control = null }
  end() {}
  /** Reading gives the status. The memory can't be read over I2C. */
  read() { return this.on ? 0 : 0x40 }

  write(byte) {
    if (this.control === null) { this.control = byte; return true }
    if (this.control & 0x40) this.data(byte)
    else this.instruct(byte)
    if (this.control & 0x80) this.control = null // only one byte belonged to it
    return true
  }

  instruct(byte) {
    if (this.waiting) {
      this.given.push(byte)
      if (!--this.waiting) this.carryOut(this.command, this.given)
      return
    }
    this.command = byte
    this.given = []
    this.waiting = SSD1306_ARGUMENTS[byte] ?? 0
    if (!this.waiting) this.carryOut(byte, [])
  }

  carryOut(c, [a, b]) {
    if (c < 0x20) { // both halves of the first column, only for page addressing
      if (this.mode !== 2) return
      this.firstColumn = c < 0x10 ? (this.firstColumn & 0x70) | c : (this.firstColumn & 0x0f) | ((c & 7) << 4)
      this.column = this.firstColumn
    } else if (c === 0x20) { if ((a & 3) < 3) this.mode = a & 3 }
    else if (c === 0x21) { if (this.mode !== 2) { this.columns = [a & 127, b & 127]; this.column = a & 127 } }
    else if (c === 0x22) { if (this.mode !== 2) { this.pages = [a & 7, b & 7]; this.page = a & 7 } }
    else if (c === 0x2f) this.scrolled = true
    else if (c >= 0x40 && c < 0x80) this.start = c & 63
    else if (c === 0x81) this.contrast = a
    else if (c === 0x8d) this.pump = !!(a & 4)
    else if (c === 0xa0 || c === 0xa1) this.mirrored = c === 0xa1
    else if (c === 0xa4 || c === 0xa5) this.all = c === 0xa5
    else if (c === 0xa6 || c === 0xa7) this.inverse = c === 0xa7
    else if (c === 0xa8) { if ((a & 63) >= 15) this.lines = (a & 63) + 1 }
    else if (c === 0xae || c === 0xaf) { this.on = c === 0xaf; this.everOn ||= this.on }
    else if (c >= 0xb0 && c < 0xb8) { if (this.mode === 2) this.page = c & 7 }
    else if (c === 0xc0 || c === 0xc8) this.flipped = c === 0xc8
    else if (c === 0xd3) this.offset = a & 63
    else if (c === 0xda) this.comPins = a
    this.changed = true
  }

  data(byte) {
    // The mirroring decides where a byte is stored, so it doesn't turn what is there already.
    this.memory[this.page * 128 + (this.mirrored ? 127 - this.column : this.column)] = byte
    this.drawn = this.changed = true
    const next = (at, [first, last]) => (at === last ? first : (at + 1) & (last > 7 ? 127 : 7))
    if (this.mode === 2) this.column = this.column === 127 ? this.firstColumn : this.column + 1
    else if (this.mode === 0) {
      const over = this.column === this.columns[1]
      this.column = over ? this.columns[0] : (this.column + 1) & 127
      if (over) this.page = next(this.page, this.pages)
    } else {
      const over = this.page === this.pages[1]
      this.page = over ? this.pages[0] : (this.page + 1) & 7
      if (over) this.column = this.column === this.columns[1] ? this.columns[0] : (this.column + 1) & 127
    }
  }

  picture() {
    if (!this.powered || !this.on || !this.pump) return { light: 0, rows: new Uint8Array(1024) }
    const rows = new Uint8Array(1024)
    for (let com = 0; com < 64; com++) {
      const line = ((this.flipped ? this.lines - 1 - com : com) + this.offset) & 63
      if (line >= this.lines) continue
      const stored = (line + this.start) & 63
      const y = 63 - com
      for (let segment = 0; segment < 128; segment++) {
        const bit = (this.memory[(stored >> 3) * 128 + segment] >> (stored & 7)) & 1
        if (this.all || !!bit !== this.inverse) rows[y * 16 + ((127 - segment) >> 3)] |= 0x80 >> ((127 - segment) & 7)
      }
    }
    return { light: (this.contrast + 1) / 256, rows }
  }

  remarks() {
    const out = []
    if (!this.everOn) out.push('It stays dark, because the code never turns it on (command 0xAF).')
    else if (this.on && !this.pump) out.push('It stays dark, because the code doesn’t start its charge pump (commands 0x8D, 0x14).')
    if (this.everOn && !this.drawn) out.push('The code turns it on but draws nothing, so it only shows accidental dots.')
    if ((this.comPins & 0x30) !== 0x10) out.push('The code sets it up for another kind of glass (command 0xDA). A display of 128x64 needs 0x12, or its lines get mixed up.')
    if (this.scrolled) out.push('Its own scrolling (command 0x2F) isn’t imitated, so the picture stands still here.')
    return out
  }
}

const BME280_TIMES = [0.0005, 0.0625, 0.125, 0.25, 0.5, 1, 0.01, 0.02]
const times = (setting) => (setting ? 2 ** (Math.min(setting, 5) - 1) : 0)
/**
 * Calibration as a real sensor has it in its memory. The first two groups are the example of the BMP280, whose formulas are
 * the same. Every sensor has other numbers, and code has to use them, so these are as good as any.
 */
const T1 = 27504, T2 = 26435, T3 = -1000
const P = [0, 36477, -10685, 3024, 2855, 140, -7, 15500, -14600, 6000]
const H1 = 75, H2 = 370, H3 = 0, H4 = 313, H5 = 50, H6 = 30

const fine = (raw) => {
  const a = raw / 16384 - T1 / 1024
  const b = raw / 131072 - T1 / 8192
  return a * T2 + b * b * T3
}
const pascal = (raw, t) => {
  let a = t / 2 - 64000
  let b = (a * a * P[6]) / 32768 + a * P[5] * 2
  b = b / 4 + P[4] * 65536
  a = ((P[3] * a * a) / 524288 + P[2] * a) / 524288
  a = (1 + a / 32768) * P[1]
  const p = ((1048576 - raw - b / 4096) * 6250) / a
  return p + ((P[9] * p * p) / 2147483648 + (p * P[8]) / 32768 + P[7]) / 16
}
const relative = (raw, t) => {
  const a = t - 76800
  const b = (raw - (H4 * 64 + (H5 / 16384) * a)) * ((H2 / 65536) * (1 + (H6 / 67108864) * a * (1 + (H3 / 67108864) * a)))
  return b * (1 - (H1 * b) / 524288)
}
/** The raw number for which a formula gives this result. */
function inverse(formula, wanted, bits, rising) {
  let low = 0
  let high = 2 ** bits - 1
  while (high - low > 1) {
    const middle = Math.floor((low + high) / 2)
    if (formula(middle) < wanted === rising) low = middle
    else high = middle
  }
  return Math.abs(formula(low) - wanted) < Math.abs(formula(high) - wanted) ? low : high
}

/**
 * Sensor BME280 for temperature, humidity and pressure. It gives raw numbers, which the code has to convert with the calibration.
 * Bosch Sensortec BST-BME280-DS001 rev 1.23. It measures exactly what is set, without the noise of a real one.
 */
class Bme280 extends RegisterChip {
  reset() {
    Object.assign(this, {
      humidity: 0, latched: 0, measure: 0, config: 0, startAt: 0, doneAt: null, memory: {},
      results: [0x80, 0, 0, 0x80, 0, 0, 0x80, 0], shown: [0x80, 0, 0, 0x80, 0, 0, 0x80, 0],
    })
  }

  begin(reading) {
    super.begin(reading)
    this.update()
    this.shown = this.results // so that one reading never mixes two measurements
  }
  /** After the first register, writing takes pairs of a register and its value. */
  write(byte) {
    if (this.addressed) { this.pointer = byte; this.addressed = false }
    else { this.set(this.pointer, byte); this.addressed = true }
    return true
  }

  get(r) {
    if (r >= 0x88 && r <= 0x9f) {
      const word = [T1, T2, T3, ...P.slice(1)][(r - 0x88) >> 1] & 0xffff
      return r & 1 ? word >> 8 : word & 0xff
    }
    const high = [H2 & 0xff, H2 >> 8, H3, H4 >> 4, (H4 & 15) | ((H5 & 15) << 4), H5 >> 4, H6]
    if (r >= 0xe1 && r <= 0xe7) return high[r - 0xe1]
    if (r >= 0xf7 && r <= 0xfe) return this.shown[r - 0xf7]
    switch (r) {
      case 0xa1: return H1
      case 0xd0: return 0x60
      case 0xf2: return this.humidity
      case 0xf3: return this.doneAt !== null && this.now() >= this.startAt ? 8 : 0
      case 0xf4: return this.measure
      case 0xf5: return this.config
      default: return 0
    }
  }
  set(r, byte) {
    this.update()
    if (r === 0xe0 && byte === 0xb6) this.reset()
    if (r === 0xf2) this.humidity = byte & 7
    if (r === 0xf5) { this.config = byte & 0xfd; this.memory = {} }
    if (r !== 0xf4) return
    const busy = this.doneAt !== null && this.now() >= this.startAt
    this.measure = byte
    this.latched = this.humidity
    if (busy) return // the running measurement ends first
    this.doneAt = null
    if (byte & 3) this.start(this.now())
  }

  start(at) {
    const [t, p, h] = [times(this.measure >> 5), times((this.measure >> 2) & 7), times(this.latched)]
    this.startAt = at
    this.doneAt = at + (1 + 2 * t + (p && 2 * p + 0.5) + (h && 2 * h + 0.5)) / 1000
  }
  /** Finish the measurements that ended meanwhile. */
  update() {
    while (this.doneAt !== null && this.doneAt <= this.now()) {
      this.store(this.doneAt)
      if ((this.measure & 3) === 3) this.start(this.doneAt + BME280_TIMES[this.config >> 5])
      else { this.doneAt = null; this.measure &= 0xfc }
    }
  }
  store(at) {
    const filter = 2 ** Math.min((this.config >> 2) & 7, 4)
    const smooth = (name, raw, setting) => {
      this.memory[name] = this.memory[name] === undefined ? raw : (this.memory[name] * (filter - 1) + raw) / filter
      const step = filter > 1 ? 1 : 2 ** (5 - Math.min(setting, 5)) // 16 bits, or more with oversampling
      return Math.min(0xfffff, Math.round(this.memory[name] / step) * step)
    }
    const [st, sp] = [this.measure >> 5, (this.measure >> 2) & 7]
    const exact = inverse((raw) => fine(raw) / 5120, this.value('temperature', at), 20, true)
    const t = st ? smooth('t', exact, st) : 0x80000
    const warm = Math.trunc(fine(st ? t : exact)) // the code converts with the temperature that it read
    const p = sp ? smooth('p', inverse((raw) => pascal(raw, warm), this.value('pressure', at) * 100, 20, false), sp) : 0x80000
    const h = this.latched ? inverse((raw) => relative(raw, warm), this.value('humidity', at), 16, true) : 0x8000
    this.results = [p >> 12, (p >> 4) & 0xff, (p & 15) << 4, t >> 12, (t >> 4) & 0xff, (t & 15) << 4, h >> 8, h & 0xff]
  }

  remarks() { return this.measure & 0xfc || this.latched ? [] : ['The code never starts a measurement (register 0xF4), so its results mean nothing.'] }
}

const DAY = 86_400_000
const bcd = (n) => (Math.floor(n / 10) << 4) | (n % 10)
const unbcd = (b) => (b >> 4) * 10 + (b & 15)

/**
 * Clock DS3231, Maxim Integrated 19-5170 rev 10. Without a set time it starts as a new one: 1 January 2000 with the flag that says so.
 * The pins for its alarms and square waves do nothing here, but the alarm flags can be read.
 */
class Ds3231 extends RegisterChip {
  /** Milliseconds since 1970 that its battery kept, or undefined. */
  set clock(time) { this.kept = time }

  reset() {
    this.base = this.kept !== undefined ? this.kept + (this.now() * 1000) : Date.UTC(2000, 0, 1)
    this.since = this.now()
    this.weekday = this.kept !== undefined ? ((new Date(this.base).getUTCDay() + 6) % 7) + 1 : 1
    this.registers = new Uint8Array(19)
    this.registers[0x0e] = 0x1c
    this.registers[0x0f] = this.kept !== undefined ? 0x08 : 0x88
    this.half = this.century = false
    this.checked = Math.floor(this.elapsed())
    this.converted = this.now() > 0 ? this.now() + 0.2 : 0 // on since long before, if the run starts with it
    this.asked = false
    this.measureAt(this.converted)
    this.written = null
    this.copy = []
  }

  elapsed() { return this.base / 1000 + (this.now() - this.since) }
  measureAt(at) {
    if (at > 0 && this.now() < at) return
    const quarters = Math.round(Math.max(-40, Math.min(85, this.value('temperature', at))) * 4)
    this.registers[0x11] = (quarters >> 2) & 0xff
    this.registers[0x12] = (quarters & 3) << 6
  }

  /** Bring everything up to now. */
  update() {
    const now = this.now()
    if (this.converted !== null && now >= this.converted) {
      this.measureAt(this.converted)
      if (this.asked) this.registers[0x0e] &= ~0x20
      this.asked = false
      this.next = this.converted + 64
      this.converted = null
    }
    while (this.converted === null && now >= this.next) { this.measureAt(this.next); this.next += 64 }
    for (const last = Math.floor(this.elapsed()); this.checked < last;) this.alarms(new Date(++this.checked * 1000))
  }
  day(ms) { return ((this.weekday - 1 + Math.floor(ms / DAY) - Math.floor(this.base / DAY)) % 7) + 1 }
  hours(h) { return this.half ? 0x40 | (h >= 12 ? 0x20 : 0) | bcd(h % 12 || 12) : bcd(h) }

  /** The seven registers of the time. */
  time(d) {
    return [
      bcd(d.getUTCSeconds()), bcd(d.getUTCMinutes()), this.hours(d.getUTCHours()), this.day(d.getTime()), bcd(d.getUTCDate()),
      bcd(d.getUTCMonth() + 1) | (this.century !== d.getUTCFullYear() >= 2100 ? 0x80 : 0), bcd(d.getUTCFullYear() % 100),
    ]
  }
  alarms(d) {
    const time = this.time(d)
    const matches = (from, first) => {
      const set = this.registers.subarray(from)
      for (let i = first; i < 3; i++) if (!(set[i - first] & 0x80) && (set[i - first] & 0x7f) !== time[i]) return false
      const day = set[3 - first]
      return !!(day & 0x80) || (day & 0x3f) === (day & 0x40 ? time[3] : time[4])
    }
    if (matches(0x07, 0)) this.registers[0x0f] |= 1
    if (time[0] === 0 && matches(0x0b, 1)) this.registers[0x0f] |= 2
  }

  begin(reading) {
    super.begin(reading)
    this.end()
    this.latch()
  }
  latch() {
    this.update()
    this.copy = this.time(new Date(this.elapsed() * 1000))
  }
  after(r) {
    const next = r >= 0x12 ? 0 : r + 1
    if (!next && !this.written) this.latch()
    return next
  }
  get(r) {
    if (r < 7) return this.copy[r]
    if (r === 0x0f) return this.registers[r] | (this.converted !== null ? 4 : 0)
    return this.registers[r] ?? 0
  }
  set(r, byte) {
    if (r < 7) {
      this.written ??= { registers: [...this.copy], seconds: null }
      this.written.registers[r] = byte
      if (r === 0) this.written.seconds = this.now()
    } else if (r === 0x0e) {
      this.registers[r] = byte
      if (byte & 0x20 && this.converted === null) { this.converted = this.now() + 0.2; this.asked = true }
    } else if (r === 0x0f) {
      const old = this.registers[r]
      this.registers[r] = (byte & 0x08) | (old & byte & 0x83)
    } else if (r < 0x11) this.registers[r] = byte
  }
  /** A new time counts as a whole, so that a day that doesn't exist for a moment does no harm. */
  end() {
    if (!this.written) return
    const { registers: [s, m, h, w, d, month, y], seconds } = this.written
    this.written = null
    this.half = !!(h & 0x40)
    this.century = !!(month & 0x80)
    const hour = this.half ? (unbcd(h & 0x1f) % 12) + (h & 0x20 ? 12 : 0) : unbcd(h & 0x3f)
    // Writing the seconds starts a new second. Otherwise the running one goes on.
    const part = seconds === null ? (this.elapsed() % 1) * 1000 : (this.now() - seconds) * 1000
    this.base = Date.UTC(2000 + unbcd(y), unbcd(month & 0x1f) - 1, unbcd(d & 0x3f), hour, unbcd(m & 0x7f), unbcd(s & 0x7f)) + part
    this.since = this.now()
    this.weekday = w & 7
    this.checked = Math.floor(this.elapsed())
  }
}

/**
 * Magnetic angle sensor AS5600, ams datasheet v1-06. The magnet is always there and strong enough. Its analog output isn't
 * imitated, and neither is burning settings for good.
 */
class As5600 extends RegisterChip {
  reset() { this.settings = new Uint8Array(9) }
  word(r) { return ((this.settings[r] & 15) << 8) | this.settings[r + 1] }
  raw() { return Math.round((this.value('angle') / 360) * 4096) & 4095 }
  angle() {
    const from = this.word(1)
    const range = this.word(5) || (this.word(3) ? (this.word(3) - from) & 4095 : 0) || 4096
    return Math.min(4095, Math.floor((((this.raw() - from) & 4095) * 4096) / range))
  }
  begin(reading) {
    super.begin(reading)
    this.held = { 0x0c: this.raw(), 0x0e: this.angle(), 0x1b: 2048 }
    this.high = this.pointer
  }
  get(r) {
    if (r < 9) return this.settings[r]
    if (r === 0x0b) return 0x20
    if (r === 0x1a) return 64
    const word = this.held[r] ?? this.held[r - 1]
    return word === undefined ? 0 : r in this.held ? word >> 8 : word & 0xff
  }
  set(r, byte) { if (r > 0 && r < 9) this.settings[r] = byte }
  /** The three results can be read again and again without choosing the register again. */
  after(r) { return !this.addressed && r - 1 in this.held && this.high === r - 1 ? r - 1 : (r + 1) & 0xff }
}

/** Segments DP A B C D E F G of the letters that the chip can show by itself. */
const CODE_B = [0x7e, 0x30, 0x6d, 0x79, 0x33, 0x5b, 0x5f, 0x70, 0x7f, 0x7b, 0x01, 0x4f, 0x37, 0x0e, 0x67, 0x00]

/**
 * LED driver MAX7219 with a matrix of 8x8, Maxim 19-4452 rev 4. Digit 0 is the top row and D7 the left column; how a real module
 * is soldered in can turn that.
 */
class Max7219 extends Chip {
  size = [8, 8]

  reset() { Object.assign(this, { register: 0, latch: null, digits: new Uint8Array(8), decode: 0, intensity: 0, limit: 0, running: false, test: false, everOn: false }) }

  get out() { return this.powered ? (this.register >> 15) & 1 : 0 }
  shift(bit) { this.register = ((this.register << 1) | bit) & 0xffff }
  select(high) {
    if (high && this.latch === false) this.store((this.register >> 8) & 15, this.register & 0xff)
    this.latch = high
  }
  store(address, data) {
    if (address >= 1 && address <= 8) this.digits[address - 1] = data
    else if (address === 9) this.decode = data
    else if (address === 10) this.intensity = data & 15
    else if (address === 11) this.limit = data & 7
    else if (address === 12) { this.running = !!(data & 1); this.everOn ||= this.running }
    else if (address === 15) this.test = !!(data & 1)
    this.changed = true
  }

  picture() {
    if (!this.powered || !(this.running || this.test)) return { light: 0, rows: new Uint8Array(8) }
    if (this.test) return { light: 31 / 32, rows: new Uint8Array(8).fill(0xff) }
    const rows = this.digits.map((d, i) => (i > this.limit ? 0 : (this.decode >> i) & 1 ? (d & 0x80) | CODE_B[d & 15] : d))
    return { light: (2 * this.intensity + 1) / 32, rows }
  }

  remarks() {
    if (!this.everOn) return ['It stays dark, because the code never ends its sleep (register 0x0C, value 1).']
    return this.running && this.limit < 7 ? [`The code lets it show only ${this.limit + 1} of its 8 rows (register 0x0B).`] : []
  }
}

export const DEVICES = { ssd1306: Ssd1306, bme280: Bme280, ds3231: Ds3231, as5600: As5600, max7219: Max7219 }
