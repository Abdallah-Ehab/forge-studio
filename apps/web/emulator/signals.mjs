// Chips with signals of their own, on one to eight wires, by their datasheets. See `devices.mjs` and `LineChip`.
import { LineChip } from './chip.mjs'

const US = 1e-6

/** Ultrasonic distance sensor HC-SR04, Elecfreaks. Its answer starts about 0.45 ms after the trigger, and lasts 58 us per cm. */
class HcSr04 extends LineChip {
  reset() { Object.assign(this, { rise: null, busy: false, short: 0, hasty: 0, last: -1 }); this.drive('echo', 0) }
  level(line, high) {
    if (line !== 'trig') return
    if (high) { this.rise = this.now(); return }
    if (this.rise === null) return
    const width = this.now() - this.rise
    this.rise = null
    if (width < 9 * US) { this.short++; return }
    if (this.busy) return
    const now = this.now()
    if (this.last >= 0 && now - this.last < 0.02) this.hasty++
    this.last = now
    this.calls++
    this.answers++
    this.busy = true
    const distance = this.value('distance')
    const length = distance > 400 ? 0.038 : Math.max(2, distance) * 58 * US // 38 ms without an echo
    if (distance > 400) this.nothing = true
    this.at(now + 450 * US, () => this.drive('echo', 1))
    this.at(now + 450 * US + length, () => { this.drive('echo', 0); this.busy = false })
  }
  remarks() {
    return [
      ...(this.short ? [`${this.short} pulses at TRIG were shorter than 10 us, so it ignored them.`] : []),
      ...(this.hasty ? ['The code measures again very soon. Wait 60 ms in between, or a real one hears the sound of the time before.'] : []),
      ...(this.nothing ? ['Beyond 400 cm it heard no echo, so ECHO stayed high for 38 ms.'] : []),
      ...(this.calls || this.short ? [] : ['The code never sent a pulse to TRIG.']),
    ]
  }
}

/** Humidity sensors DHT11 and DHT22 (Aosong). They differ in how long the start signal is, how often they measure, and in the numbers. */
class Dht extends LineChip {
  reset() { Object.assign(this, { fell: null, busy: false, short: 0, hasty: 0, measured: -Infinity, bytes: null, ready: this.now() > 0 ? this.now() + 1 : 0 }) }
  level(line, high) {
    if (this.busy) return
    if (!high) { this.fell = this.now(); return }
    if (this.fell === null) return
    const width = this.now() - this.fell
    this.fell = null
    if (width < this.start) { if (width > 100 * US) this.short++; return }
    this.calls++
    if (this.now() < this.ready) { this.early = true; return }
    this.answers++
    this.send()
  }
  send() {
    const now = this.now()
    if (now - this.measured >= this.pause) { this.bytes = this.measure(); this.measured = now }
    else this.hasty++ // it gives the old numbers again
    const [a, b, c, d] = this.bytes
    let t = now + 30 * US
    const hold = (level, us) => { this.at(t, () => this.drive('data', level)); t += us * US }
    this.busy = true
    hold(0, 80)
    hold(null, 80)
    for (const byte of [a, b, c, d, (a + b + c + d) & 0xff]) for (let bit = 7; bit >= 0; bit--) { hold(0, 50); hold(null, (byte >> bit) & 1 ? 70 : 27) }
    hold(0, 50)
    hold(null, 5)
    this.at(t, () => { this.busy = false; this.fell = null })
  }
  remarks() {
    return [
      ...(this.short ? [`The code pulls DATA low too briefly. It needs ${this.start * 1000 > 5 ? '18' : '1'} ms.`] : []),
      ...(this.early ? ['It needs a second after switching on before it answers.'] : []),
      ...(this.hasty ? [`The code asks more often than every ${this.pause} s, so it got old numbers in between.`] : []),
      ...(this.calls || this.short ? [] : ['The code never asked it.']),
    ]
  }
}
class Dht11 extends Dht {
  start = 0.0175
  pause = 1
  measure() { return [Math.round(this.value('humidity')), 0, Math.round(this.value('temperature')), 0] }
}
class Dht22 extends Dht {
  start = 0.00095
  pause = 2
  measure() {
    const [h, t] = [Math.round(this.value('humidity') * 10), Math.round(this.value('temperature') * 10)]
    const signed = Math.abs(t) | (t < 0 ? 0x8000 : 0)
    return [h >> 8, h & 0xff, signed >> 8, signed & 0xff]
  }
}

/** The check byte of 1-Wire. */
function crc8(bytes) {
  let crc = 0
  for (let byte of bytes) for (let i = 0; i < 8; i++) { const mix = (crc ^ byte) & 1; crc >>= 1; if (mix) crc ^= 0x8c; byte >>= 1 }
  return crc
}

/**
 * Thermometer DS18B20 on 1-Wire, Dallas 050400. Each one has its own number, made from its name in the circuit. Alarms and power from
 * the data wire aren't imitated.
 */
class Ds18b20 extends LineChip {
  constructor(now, settings) {
    super(now, settings)
    let hash = 0x811c9dc5
    for (const letter of settings.ref ?? '') hash = Math.imul(hash ^ letter.charCodeAt(0), 0x01000193) >>> 0
    const number = [0x28, hash & 0xff, (hash >> 8) & 0xff, (hash >> 16) & 0xff, hash >>> 24, 0, 0]
    this.rom = [...number, crc8(number)]
    this.kept = [75, 70, 0x7f]
  }
  reset() {
    this.pad = [0x50, 0x05, ...this.kept, 0xff, 0x0c, 0x10]
    Object.assign(this, { fell: null, mode: 'idle', until: 0, sending: null, bits: [], asked: false, mine: false })
  }

  level(line, high) {
    const now = this.now()
    if (!high) {
      if (this.mine) return
      this.fell = now
      if (this.mode === 'idle') return
      if (this.sending) { // the code reads: hold the line down for a zero
        const bit = this.sending()
        if (!bit) { this.mine = true; this.drive('dq', 0); this.at(now + 30 * US, () => { this.mine = false; this.drive('dq', null) }) }
      } else { // the code writes: look in the middle of the slot
        this.at(now + 30 * US, () => { if (this.fell === now && this.mode !== 'idle') this.take(this.low ? 0 : 1) })
      }
      this.low = true
      return
    }
    this.low = false
    if (this.fell !== null && now - this.fell >= 470 * US) this.present()
  }
  /** After a long low pulse, all of them say that they are there. */
  present() {
    this.calls++
    this.answers++
    this.sending = null
    this.bits = []
    this.mode = 'idle'
    this.fell = null
    const now = this.now()
    this.at(now + 30 * US, () => { this.mine = true; this.drive('dq', 0) })
    this.at(now + 150 * US, () => { this.mine = false; this.drive('dq', null); this.mode = 'rom'; this.fell = null })
  }

  take(bit) {
    if (this.mode === 'search') { // the code chose this branch
      const own = (this.rom[this.at_ >> 3] >> (this.at_ & 7)) & 1
      if (bit !== own) { this.mode = 'idle'; return }
      if (++this.at_ === 64) { this.mode = 'command'; this.bits = [] } else this.offer()
      return
    }
    this.bits.push(bit)
    if (this.mode === 'match' || this.mode === 'write') {
      const wanted = this.mode === 'match' ? 64 : 24
      if (this.bits.length < wanted) return
      const bytes = Array.from({ length: wanted / 8 }, (_, i) => this.byte(i))
      this.bits = []
      if (this.mode === 'match') this.mode = bytes.every((b, i) => b === this.rom[i]) ? 'command' : 'idle'
      else { this.pad.splice(2, 3, bytes[0], bytes[1], (bytes[2] & 0x60) | 0x1f); this.mode = 'idle' }
      return
    }
    if (this.bits.length < 8) return
    const command = this.byte(0)
    this.bits = []
    if (this.mode === 'rom') this.choose(command)
    else this.work(command)
  }
  byte(i) { return this.bits.slice(8 * i, 8 * i + 8).reduce((sum, bit, n) => sum | (bit << n), 0) }

  choose(command) {
    if (command === 0xcc) this.mode = 'command'
    else if (command === 0x55) this.mode = 'match'
    else if (command === 0x33) { this.mode = 'command'; this.say(this.rom, true) }
    else if (command === 0xf0) { this.mode = 'search'; this.at_ = 0; this.offer() }
    else this.mode = 'idle'
  }
  /** One bit of its number and then its opposite, so that the code notices when two of them differ. */
  offer() {
    const own = (this.rom[this.at_ >> 3] >> (this.at_ & 7)) & 1
    let n = 0
    this.sending = () => { if (++n === 2) this.sending = null; return n === 1 ? own : 1 - own }
  }
  say(bytes, once) {
    let n = 0
    this.sending = () => {
      const bit = n < bytes.length * 8 ? (bytes[n >> 3] >> (n & 7)) & 1 : 1
      if (++n === bytes.length * 8 && once) { this.sending = null; this.bits = [] }
      return bit
    }
  }
  work(command) {
    if (command === 0x44) {
      const bits = 9 + ((this.pad[4] >> 5) & 3)
      this.until = this.now() + 0.75 / 2 ** (12 - bits)
      const warm = this.value('temperature')
      this.asked = true
      this.at(this.until, () => {
        const raw = (Math.floor(warm * 16 + 1e-6) >> (12 - bits)) << (12 - bits)
        this.pad[0] = raw & 0xff
        this.pad[1] = (raw >> 8) & 0xff
      })
      this.sending = () => (this.now() < this.until ? 0 : 1)
    } else if (command === 0xbe) {
      if (this.now() < this.until) this.hasty = true
      if (!this.asked) this.unasked = true
      this.say([...this.pad, crc8(this.pad)], false)
    } else if (command === 0x4e) this.mode = 'write'
    else if (command === 0x48) { this.kept = this.pad.slice(2, 5); this.sending = () => 1 }
    else if (command === 0xb8) { this.pad.splice(2, 3, ...this.kept); this.sending = () => 1 }
    else if (command === 0xb4) this.sending = () => 1 // it has a supply of its own
    else this.mode = 'idle'
  }
  remarks() {
    return [
      ...(this.hasty ? ['The code reads before the measurement is done, so it gets the old number. It takes 750 ms.'] : []),
      ...(this.unasked ? ['The code read it without a measurement (command 0x44), so it said 85 degrees.'] : []),
      ...(this.calls ? [] : ['The code never sent it a reset pulse.']),
    ]
  }
}

/** The numbers of the usual small remote control with 20 buttons, as they are sent: the highest bit first. */
const REMOTE = {
  Power: 162, Menu: 226, Test: 34, Plus: 2, Back: 194, Previous: 224, Play: 168, Next: 144, Minus: 152, C: 176,
  0: 104, 1: 48, 2: 24, 3: 122, 4: 16, 5: 56, 6: 90, 7: 66, 8: 74, 9: 82,
}
/** Infrared receiver TSOP382.. (Vishay 82491) with somebody who holds a remote control in the NEC code (Vishay 80071). */
class IrReceiver extends LineChip {
  reset() { this.free = 0; this.round = 0; this.drive('out', 1); this.moved() }
  moved() {
    const key = this.value('key')
    const round = ++this.round
    if (!key || !(key in REMOTE)) return
    const start = Math.max(this.now(), this.free) + 0.001
    this.calls++
    this.answers++
    const number = REMOTE[key]
    const bits = [0x00, 0xff, number, 0xff ^ number].flatMap((byte) => Array.from({ length: 8 }, (_, i) => (byte >> (7 - i)) & 1))
    this.flash(start, [[9000, 4500], ...bits.map((bit) => [562, bit ? 1688 : 563]), [562, 0]])
    this.free = start + 0.108
    const again = (at) => this.at(at, () => {
      if (this.round !== round) return // let go meanwhile
      this.flash(at, [[9000, 2250], [562, 0]])
      this.free = at + 0.108
      again(at + 0.108)
    })
    again(start + 0.108)
  }
  /** Flashes of light and pauses, in us. The output is low during a flash. */
  flash(t, list) {
    for (const [light, dark] of list) {
      this.at(t, () => this.drive('out', 0))
      this.at(t + light * US, () => this.drive('out', 1))
      t += (light + dark) * US
    }
  }
  remarks() { return this.calls ? [] : ['Nobody pressed a button on the remote control.'] }
}

/**
 * Radio receiver with a PPM output (FlySky FS-iA6B). The time from one rising edge to the next is a channel, 1 to 2 ms. Between
 * the channels the line is low for 0.3 ms, and it stays high for the rest of the 22.5 ms.
 */
class PpmReceiver extends LineChip {
  reset() { this.drive('ppm', 1); this.round(this.now() + 0.005) }
  round(t) {
    this.at(t, () => {
      this.calls++
      this.answers++
      const stick = (name) => 1500 + 5 * Math.max(-100, Math.min(100, this.value(name)))
      const lever = (name) => 1000 + 10 * Math.max(0, Math.min(100, this.value(name)))
      const all = [stick('roll'), stick('pitch'), lever('throttle'), stick('yaw'), lever('switch_a'), lever('knob'), 1500, 1500]
      let at = t
      for (const us of [...all, 0]) {
        const low = at
        this.at(low, () => this.drive('ppm', 0))
        this.at(low + 300 * US, () => this.drive('ppm', 1))
        at += us * US
      }
      this.round(t + 0.0225)
    })
  }
}

const CLICK = 0.02
/** Rotary encoder KY-040. Clockwise, CLK goes low a quarter of a click before DT. */
class Encoder extends LineChip {
  reset() { this.place = Math.round(this.value('position')); this.turning = false; this.moved('pressed') }
  moved(name) {
    if (name === 'pressed') { this.drive('sw', this.value('pressed') ? 0 : null); return }
    if (!this.turning) this.turn(this.now())
  }
  turn(t) {
    const way = Math.sign(Math.round(this.value('position')) - this.place)
    this.turning = way !== 0
    if (!way) return
    this.calls++
    this.answers++
    this.place += way
    const [first, second] = way > 0 ? ['clk', 'dt'] : ['dt', 'clk']
    ;[[first, 0], [second, 0], [first, null], [second, null]].forEach(([line, level], n) => this.at(t + (n * CLICK) / 4, () => this.drive(line, level)))
    this.at(t + CLICK, () => this.turn(t + CLICK))
  }
}

const KEYS = '123A456B789C*0#D'
/** Keypad with four rows and four columns. A pressed key connects its row with its column, whichever of them the code pulls low. */
class Keypad extends LineChip {
  reset() { this.moved() }
  moved() {
    const key = this.value('key')
    const n = key ? KEYS.indexOf(key) : -1
    if (n >= 0) { this.calls++; this.answers++ }
    this.tie(n < 0 ? null : [`r${(n >> 2) + 1}`, `c${(n & 3) + 1}`])
  }
  /** From `buses.mjs`: connects two of its lines, and lets go of those before. */
  tie = () => {}
}

/**
 * LEDs with a chip in each, WS2812B (Worldsemi). A bit is high for 0.4 or 0.8 us. The LEDs show the new colours after 50 us of low.
 * What is too much for this strip goes on to the one behind it.
 */
class Ws2812 extends LineChip {
  constructor(now, settings) {
    super(now, settings)
    this.count = Math.max(1, Math.min(256, Math.round(settings.pixels ?? 8)))
    this.size = [this.count, 1]
  }
  reset() {
    this.colours = new Uint8Array(3 * this.count)
    Object.assign(this, { coming: new Uint8Array(3 * this.count), bits: 0, rise: null, fall: -1, waiting: false, odd: 0, seen: 0 })
  }
  level(line, high) {
    const now = this.now()
    if (high) { this.rise = now; return }
    if (this.rise === null) return
    const width = (now - this.rise) / US
    this.rise = null
    this.fall = now
    if (width < 0.2 || width > 1.1 || (width > 0.58 && width < 0.62)) this.odd++
    this.seen++
    this.bit(width > 0.6 ? 1 : 0)
    if (!this.waiting) { this.waiting = true; this.at(now + 60 * US, () => this.rest()) }
  }
  bit(value) {
    const n = this.bits++
    if (n >= 24 * this.count) { if (this.next) this.next.pass(value); return }
    if (value) this.coming[n >> 3] |= 0x80 >> (n & 7)
  }
  /** From the strip before this one. */
  pass(value) {
    if (!this.powered) return
    this.fall = this.now()
    this.seen++
    this.bit(value)
    if (!this.waiting) { this.waiting = true; this.at(this.now() + 60 * US, () => this.rest()) }
  }
  rest() {
    if (this.now() - this.fall < 50 * US || this.rise !== null) { this.at(Math.max(this.fall, this.now()) + 55 * US, () => this.rest()); return }
    this.waiting = false
    this.calls++
    if (this.bits >= 24) this.answers++
    if (this.bits % 24 && this.bits < 24 * this.count) this.torn = true
    for (let i = 0; i + 2 < Math.floor(Math.min(this.bits, 24 * this.count) / 24) * 3; i += 3) {
      this.colours[i] = this.coming[i + 1] // it gets green first
      this.colours[i + 1] = this.coming[i]
      this.colours[i + 2] = this.coming[i + 2]
    }
    this.coming.fill(0)
    this.bits = 0
    this.changed = true
  }
  picture() {
    const lit = this.powered && this.colours.some(Boolean)
    return { light: lit ? 1 : 0, rows: this.powered ? this.colours : new Uint8Array(3 * this.count) }
  }
  remarks() {
    return [
      ...(this.odd > this.seen / 100 ? ['Many pulses have the wrong length. A 0 is high for 0.4 us and a 1 for 0.8 us, which digitalWrite can’t do.'] : []),
      ...(this.torn ? ['Some data stopped in the middle of an LED. An interrupt may have come between: use noInterrupts() while sending.'] : []),
      ...(this.seen ? [] : ['The code never sent it anything.']),
    ]
  }
}

const BRIGHTNESS = [1, 2, 4, 10, 11, 12, 13, 14]
/** Display driver TM1637 (Titan Micro) with four digits. Bit 0 to 6 of each byte are the segments A to G; bit 7 of the second digit is the colon. */
class Tm1637 extends LineChip {
  size = [4, 1]
  reset() {
    this.digits = new Uint8Array(6)
    Object.assign(this, { clk: 1, dio: 1, open: false, bits: 0, byte: 0, confirming: false, first: true, place: 0, fixed: false, on: false, light: 0, everOn: false, wrote: false })
  }
  level(line, high) {
    this[line] = high ? 1 : 0
    if (line === 'dio') {
      if (!this.clk || this.confirming) return
      if (!high) { this.open = true; this.first = true; this.bits = this.byte = 0; this.calls++ }
      else this.open = false
      return
    }
    if (!this.open) return
    if (high) { if (!this.confirming) { this.byte |= this.dio << this.bits; this.bits++ } return }
    if (this.confirming) { this.confirming = false; this.bits = this.byte = 0; this.drive('dio', null) }
    else if (this.bits === 8) { this.confirming = true; this.drive('dio', 0); this.answers++; this.take(this.byte) }
  }
  take(byte) {
    if (!this.first) {
      if (this.place < 6) { this.digits[this.place] = byte; this.wrote = true }
      if (!this.fixed) this.place++
    } else if (byte >> 6 === 1) this.fixed = !!(byte & 4)
    else if (byte >> 6 === 3) this.place = byte & 15
    else if (byte >> 6 === 2) { this.on = !!(byte & 8); this.light = byte & 7; this.everOn ||= this.on }
    this.first = false
    this.changed = true
  }
  picture() { return { light: this.powered && this.on ? BRIGHTNESS[this.light] / 16 : 0, rows: this.digits.slice(0, 4) } }
  remarks() {
    return [
      ...(this.calls ? [] : ['The code never talked to it.']),
      ...(this.calls && !this.everOn ? ['It stays dark, because the code never turns it on (command 0x88 to 0x8F).'] : []),
      ...(this.everOn && !this.wrote ? ['The code turns it on but sends no digits.'] : []),
    ]
  }
}

/** A buzzer without electronics. It sounds as the voltage goes up and down. Two waves tell the tone, and it ends when the third is missing. */
class Buzzer extends LineChip {
  size = [1, 1]
  pace = 0.005 // the ear notices shorter notes than the eye pictures
  reset() { Object.assign(this, { rose: null, period: 0, hertz: 0, checking: false }) }
  level(line, high) {
    if (!high) return
    const now = this.now()
    const period = this.rose === null ? Infinity : now - this.rose
    this.rose = now
    if (period < 0.05) {
      const heard = 1 / period
      if (Math.abs(period - this.period) < 0.05 * period && Math.abs(heard - this.hertz) > 0.02 * heard) {
        if (!this.hertz) { this.calls++; this.answers++ }
        this.hertz = heard
        this.changed = true
      }
      this.period = period
    }
    if (!this.checking) { this.checking = true; this.listen() }
  }
  listen() {
    const pause = this.hertz ? Math.max(0.002, 2.5 / this.hertz) : 0.08
    this.at(this.rose + pause, () => {
      if (this.now() - this.rose < pause * 0.99) return this.listen()
      this.checking = false
      this.period = 0
      if (this.hertz) { this.hertz = 0; this.changed = true }
    })
  }
  picture() { return { light: this.hertz ? 1 : 0, rows: new Uint8Array(0), hertz: Math.round(this.hertz * 10) / 10 } }
  remarks() { return this.calls ? [] : ['It was silent. It only sounds when a pin goes up and down quickly, as with tone().'] }
}

export const SIGNALS = {
  hcsr04: HcSr04, dht11: Dht11, dht22: Dht22, ds18b20: Ds18b20, irreceiver: IrReceiver, ppmreceiver: PpmReceiver, encoder: Encoder, keypad: Keypad,
  ws2812: Ws2812, tm1637: Tm1637, buzzer: Buzzer,
}
