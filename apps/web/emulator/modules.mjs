// More chips on I2C: the character LCD, a motion sensor, a servo driver and a memory chip. See `devices.mjs`.
import { Chip, RegisterChip } from './chip.mjs'
import { columnsOf, letterOf } from './font.mjs'

const [RS, RW, E, LIGHT] = [1, 2, 4, 8]

/**
 * Character display HD44780 (Hitachi ADE-207-272) behind the port chip PCF8574 (TI SCPS068), wired as on the usual boards: bit 0 RS,
 * 1 RW, 2 E, 3 the light, and 4 to 7 the data. The times are those at 270 kHz. What is sent while it is busy gets lost.
 */
class Lcd1602 extends Chip {
  size = [96, 18] // letters of 5x8 with a gap of one

  reset() {
    Object.assign(this, {
      port: 0xff, wide: true, high: null, twoLines: false, on: false, cursor: false, blink: false, forward: true, moving: false,
      address: 0, custom: false, shift: 0, busyUntil: this.now() > 0 ? this.now() + 0.04 : 0, lost: 0, everOn: false, wrote: false, waitingRead: 0,
    })
    this.memory = new Uint8Array(128).fill(32)
    this.shapes = new Uint8Array(64)
  }
  begin() {}
  end() {}

  write(byte) {
    const before = this.port
    this.port = byte
    if ((before ^ byte) & LIGHT) this.changed = true
    if (before & E && !(byte & E)) { if (!(before & RW)) this.latch(before >> 4, !!(before & RS)); else this.waitingRead ^= 1 }
    return true
  }
  /** The data lines go high while the display is asked for its state: first busy and the upper half of the address. */
  read() {
    if (!(this.port & E) || !(this.port & RW)) return this.port
    const state = (this.busy() ? 0x80 : 0) | (this.address & 0x7f)
    return (this.port & 0x0f) | (this.waitingRead ? (state & 15) << 4 : state & 0xf0)
  }
  busy() { return this.now() < this.busyUntil }

  latch(nibble, data) {
    if (this.busy()) { this.lost++; return }
    if (this.wide) this.carryOut(nibble << 4, data)
    else if (this.high === null) this.high = nibble
    else { const byte = (this.high << 4) | nibble; this.high = null; this.carryOut(byte, data) }
  }
  carryOut(c, data) {
    this.busyUntil = this.now() + (data ? 41e-6 : c < 4 ? 1.52e-3 : 37e-6)
    this.changed = true
    if (data) { this.put(c); return }
    if (c & 0x80) { this.address = c & 0x7f; this.custom = false }
    else if (c & 0x40) { this.address = c & 0x3f; this.custom = true }
    else if (c & 0x20) { this.wide = !!(c & 0x10); this.twoLines = !!(c & 8); this.high = null }
    else if (c & 0x10) { if (c & 8) this.shift += c & 4 ? -1 : 1; else this.step(c & 4 ? 1 : -1) }
    else if (c & 8) { this.on = !!(c & 4); this.cursor = !!(c & 2); this.blink = !!(c & 1); this.everOn ||= this.on }
    else if (c & 4) { this.forward = !!(c & 2); this.moving = !!(c & 1) }
    else { this.address = this.shift = 0; this.custom = false; if (c & 1) { this.memory.fill(32); this.forward = true } }
  }
  put(byte) {
    if (this.custom) { this.shapes[this.address] = byte & 31; this.address = (this.address + 1) & 63; return }
    this.wrote = true
    this.memory[this.address] = byte
    this.step(this.forward ? 1 : -1)
    if (this.moving) this.shift += this.forward ? 1 : -1
  }
  /** With two lines, 0x27 is followed by 0x40, and 0x67 by 0. */
  step(by) {
    const place = this.twoLines ? (this.address & 0x3f) + (this.address & 0x40 ? 40 : 0) : this.address
    const next = (place + by + 80) % 80
    this.address = this.twoLines && next >= 40 ? next - 40 + 0x40 : next
  }

  picture() {
    if (!this.powered) return { light: 0, rows: new Uint8Array(216), text: '' }
    const rows = new Uint8Array(216)
    const text = ['', '']
    const length = this.twoLines ? 40 : 80
    for (let line = 0; line < (this.twoLines ? 2 : 1) && this.on; line++) {
      for (let i = 0; i < 16; i++) {
        const at = line * 0x40 + ((((i + this.shift) % length) + length) % length)
        const code = this.memory[at]
        text[line] += code < 16 ? '▯' : letterOf(code)
        for (let y = 0; y < 8; y++) {
          let bits = 0
          if (code < 16) bits = this.shapes[(code & 7) * 8 + y]
          else columnsOf(code).forEach((column, x) => { if ((column >> y) & 1) bits |= 16 >> x })
          if (at === this.address && !this.custom && ((this.cursor && y === 7) || this.blink)) bits = 31
          for (let x = 0; x < 5; x++) if (bits & (16 >> x)) rows[(line * 9 + y) * 12 + ((i * 6 + x) >> 3)] |= 0x80 >> ((i * 6 + x) & 7)
        }
      }
    }
    return { light: this.port & LIGHT ? 1 : 0.2, rows, text: text.map((t) => t.trimEnd()).join('\n').trimEnd() }
  }

  remarks() {
    const out = []
    if (this.lost) out.push(`${this.lost} commands came while it was busy, so it missed them. After clearing it (0x01), wait 2 ms.`)
    if (!this.everOn) out.push('It shows nothing, because the code never turns it on (command 0x0C).')
    else if (!this.wrote) out.push('The code turns it on but writes no letters.')
    if (!(this.port & LIGHT)) out.push('Its light is off (bit 3 of each byte).')
    if (this.wide && this.wrote) out.push('It still expects 8 data wires, but this board has 4: begin with the command 0x20.')
    return out
  }
}

const words = (...numbers) => numbers.flatMap((n) => { const w = Math.max(-32768, Math.min(32767, Math.round(n))) & 0xffff; return [w >> 8, w & 0xff] })

/**
 * Motion sensor MPU-6050, InvenSense RM-MPU-6000A rev 4.0. Its results change at each reading; filters, sample rate, interrupts, the
 * FIFO and the motion processor aren't imitated.
 */
class Mpu6050 extends RegisterChip {
  reset() { this.registers = new Uint8Array(128); this.registers[0x6b] = 0x40; this.shown = new Array(14).fill(0); this.woken = false }
  begin(reading) {
    super.begin(reading)
    if (!reading || this.registers[0x6b] & 0x40) return
    const g = 16384 >> ((this.registers[0x1c] >> 3) & 3)
    const turn = 131 / (1 << ((this.registers[0x1b] >> 3) & 3))
    const v = (name) => this.value(name)
    this.shown = words(
      v('acceleration_x') * g, v('acceleration_y') * g, v('acceleration_z') * g, (v('temperature') - 36.53) * 340,
      v('rotation_x') * turn, v('rotation_y') * turn, v('rotation_z') * turn,
    )
  }
  get(r) { return r === 0x75 ? 0x68 : r >= 0x3b && r <= 0x48 ? this.shown[r - 0x3b] : this.registers[r & 127] }
  set(r, byte) {
    if (r === 0x6b && byte & 0x80) { this.reset(); return }
    this.registers[r & 127] = byte
    if (r === 0x6b && !(byte & 0x40)) this.woken = true
  }
  remarks() { return this.woken ? [] : ['It sleeps, so all its results stay 0. Write 0 to register 0x6B first.'] }
}

/** PWM driver PCA9685, NXP rev 4. It counts to 4096 with a clock of 25 MHz. What hangs on its outputs doesn't move. */
class Pca9685 extends RegisterChip {
  reset() { this.registers = new Uint8Array(256); this.registers[0] = 0x11; this.registers[1] = 4; this.registers[0xfe] = 30; for (let n = 0; n < 16; n++) this.registers[9 + 4 * n] = 0x10 }
  after(r) { return this.registers[0] & 0x20 ? (r === 69 ? 0 : (r + 1) & 0xff) : r }
  get(r) { return this.registers[r] }
  set(r, byte) {
    if (r === 0xfe && !(this.registers[0] & 0x10)) { this.ignored = true; return }
    if (r === 0xfe) byte = Math.max(3, byte)
    this.registers[r] = byte
    if (r >= 0xfa && r <= 0xfd) for (let n = 0; n < 16; n++) this.registers[6 + 4 * n + r - 0xfa] = byte
  }
  remarks() {
    const r = this.registers
    if (r[0] & 0x10) return ['It sleeps, so all its outputs are off. Write 0x20 to register 0 after setting the frequency.']
    const tick = (r[0xfe] + 1) / 25 // us
    const out = []
    for (let n = 0; n < 16; n++) {
      const [on, off] = [6, 8].map((at) => r[at + 4 * n] | (r[at + 1 + 4 * n] << 8))
      if (off & 0x1000) continue
      out.push(on & 0x1000 ? `PWM${n} always on` : `PWM${n} ${Math.round((((off - on) & 4095) * tick))} us`)
    }
    return [
      ...(this.ignored ? ['The code changed the frequency while it was running, which it ignores. Let it sleep first (register 0, bit 4).'] : []),
      out.length ? `At the end its pulses were: ${out.join(', ')}, at ${(1e6 / (4096 * tick)).toFixed(0)} Hz.` : 'All its outputs are off.',
    ]
  }
}

/** Memory chip AT24C32, Atmel 0336K. It keeps its contents while the power is off, but only during one run. */
class At24c32 extends Chip {
  memory = new Uint8Array(4096).fill(0xff)
  place = 0
  refused = 0
  reset() { this.page = []; this.head = []; this.busyUntil = 0 }
  /** While it stores something, it doesn't even say that it's there. */
  get deaf() { return this.now() < this.busyUntil }
  begin(reading) { this.head = reading ? null : []; this.page = [] }
  write(byte) {
    if (this.head.length < 2) { this.head.push(byte); if (this.head.length === 2) this.place = ((this.head[0] << 8) | byte) & 4095 }
    else this.page.push(byte)
    return true
  }
  read() { const byte = this.memory[this.place]; this.place = (this.place + 1) & 4095; return byte }
  end() {
    if (!this.page.length) return
    if (this.page.length > 32) this.wrapped = true
    for (const byte of this.page) {
      if (this.settings.WP && this.place >= 3072) this.refused++
      else this.memory[this.place] = byte
      const next = (this.place & ~31) | ((this.place + 1) & 31)
      if (next < this.place && byte !== this.page.at(-1)) this.wrapped = true
      this.place = next
    }
    this.page = []
    this.busyUntil = this.now() + 0.01
  }
  remarks() {
    return [
      ...(this.wrapped ? ['The code wrote past the end of a block of 32 bytes, so the rest landed at the beginning of that block.'] : []),
      ...(this.refused ? [`${this.refused} bytes weren't stored, because WP protects the last quarter.`] : []),
    ]
  }
}

export const MODULES = { lcd1602: Lcd1602, mpu6050: Mpu6050, pca9685: Pca9685, at24c32: At24c32 }
