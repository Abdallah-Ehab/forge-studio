// @ts-nocheck: the emulator is plain JavaScript for Node
import { describe, expect, test } from 'vitest'
import { DEVICES } from '../../emulator/devices.mjs'

/** A chip with power, and a clock that the test moves. */
function chip(name, values = {}, before = () => undefined) {
  const time = { s: 0 }
  const c = new DEVICES[name](() => time.s)
  c.values = Object.fromEntries(Object.entries(values).map(([k, v]) => [k, Array.isArray(v) ? v : [[0, v]]]))
  before(c)
  c.setPower(true)
  const write = (...bytes) => { c.begin(false); const heard = bytes.map((b) => c.write(b)); c.end(); return heard }
  const read = (register, count) => { c.begin(false); c.write(register); c.begin(true); const out = Array.from({ length: count }, () => c.read()); c.end(); return out }
  return { c, time, write, read }
}

describe('SSD1306', () => {
  /** On, upright and empty. */
  const display = () => {
    const d = chip('ssd1306')
    d.command = (...bytes) => d.write(0x00, ...bytes)
    d.data = (...bytes) => d.write(0x40, ...bytes)
    d.lit = () => {
      const out = []
      const { light, rows } = d.c.picture()
      if (light) for (let y = 0; y < 64; y++) for (let x = 0; x < 128; x++) if ((rows[y * 16 + (x >> 3)] >> (7 - (x & 7))) & 1) out.push([x, y])
      return out
    }
    d.command(0x8d, 0x14, 0xa1, 0xc8, 0x20, 0x00, 0xaf)
    d.data(...new Array(1024).fill(0))
    return d
  }

  test('needs its charge pump and the command to turn on', () => {
    const { c, write } = chip('ssd1306')
    expect(c.picture().light).toBe(0)
    expect(c.remarks()[0]).toContain('0xAF')
    write(0, 0xaf)
    expect(c.picture().light).toBe(0)
    expect(c.remarks()[0]).toContain('charge pump')
    write(0, 0x8d, 0x14)
    expect(c.picture().light).toBe(0.5)
    expect(c.picture().rows.some((b) => b)).toBe(true) // the memory isn't empty after switching on
    write(0, 0x81, 0xff)
    expect(c.picture().light).toBe(1)
  })

  test('horizontal addressing fills a window and starts again', () => {
    const d = display()
    d.command(0x21, 2, 4, 0x22, 1, 2)
    d.data(0x01, 0x80, 0x01, 0x01, 0x01, 0x01, 0x03)
    expect(d.lit()).toEqual([[2, 8], [2, 9], [4, 8], [3, 15], [2, 16], [3, 16], [4, 16]].sort((a, b) => a[1] - b[1] || a[0] - b[0]))
  })

  test('vertical addressing goes down first', () => {
    const d = display()
    d.command(0x20, 0x01, 0x21, 5, 6, 0x22, 6, 7)
    d.data(1, 1, 1)
    expect(d.lit()).toEqual([[5, 48], [6, 48], [5, 56]])
  })

  test('page addressing stays on its page', () => {
    const d = display()
    d.command(0x20, 0x02, 0xb2, 0x0e, 0x17) // the example of the datasheet, with column 126
    d.data(1, 1, 1)
    expect(d.lit()).toEqual([[126, 16], [127, 16]])
  })

  test('single commands and data can follow each other in one message', () => {
    const d = display()
    d.write(0x80, 0x21, 0x80, 7, 0x80, 9, 0x40, 0x01)
    expect(d.lit()).toEqual([[7, 0]])
  })

  test('inverse, all on, and turning the picture', () => {
    const d = display()
    d.data(1)
    d.command(0xa7)
    expect(d.lit()).toHaveLength(8191)
    d.command(0xa6, 0xa5)
    expect(d.lit()).toHaveLength(8192)
    d.command(0xa4, 0xc0)
    expect(d.lit()).toEqual([[0, 63]]) // at once
    d.command(0xa0)
    expect(d.lit()).toEqual([[0, 63]]) // only for what comes next
    d.data(1)
    expect(d.lit()).toEqual([[0, 63], [126, 63]])
  })

  // Tables 10-1 and 10-2 of the datasheet: which row of the memory each COM line shows. y = 63 - COM on this glass.
  test.each([
    [0xc0, 64, 0, 0, 0, 0], [0xc0, 64, 8, 0, 0, 8], [0xc0, 64, 0, 8, 63, 7], [0xc0, 56, 8, 0, 48, null], [0xc0, 56, 8, 0, 56, 0], [0xc0, 56, 0, 8, 55, 63],
    [0xc8, 64, 0, 0, 0, 63], [0xc8, 64, 8, 0, 0, 7], [0xc8, 64, 0, 8, 8, 63], [0xc8, 48, 0, 0, 48, null], [0xc8, 48, 8, 0, 0, null], [0xc8, 48, 8, 16, 8, 63], [0xc8, 48, 0, 8, 47, 8],
  ])('scan %i, %i lines, offset %i, start %i: COM%i', (scan, lines, offset, start, com, row) => {
    for (const r of row === null ? [0, 20, 40, 63] : [row]) {
      const d = display()
      d.command(0x21, 0, 127, 0x22, r >> 3, 7)
      d.data(1 << (r & 7))
      d.command(scan, 0xa8, lines - 1, 0xd3, offset, 0x40 | start)
      const here = d.lit().some(([, y]) => y === 63 - com)
      expect(here).toBe(row !== null)
    }
  })
})

describe('BME280', () => {
  /** The integer formulas of the datasheet, chapter 4.2.3, with 64 bits as it says. */
  function convert(calibration, data) {
    const view = new DataView(new Uint8Array(calibration).buffer)
    const [T1, P1] = [0, 6].map((i) => BigInt(view.getUint16(i, true)))
    const s = (i) => BigInt(view.getInt16(i, true))
    const raw = (i) => BigInt((data[i] << 12) | (data[i + 1] << 4) | (data[i + 2] >> 4))
    const [P, T] = [raw(0), raw(3)]
    const fine = ((((T >> 3n) - (T1 << 1n)) * s(2)) >> 11n) + (((((T >> 4n) - T1) * ((T >> 4n) - T1)) >> 12n) * s(4) >> 14n)
    let a = fine - 128000n
    let b = a * a * s(16) + ((a * s(14)) << 17n) + (s(12) << 35n)
    a = ((a * a * s(10)) >> 8n) + ((a * s(8)) << 12n)
    a = (((1n << 47n) + a) * P1) >> 33n
    let p = ((((1048576n - P) << 31n) - b) * 3125n) / a
    a = (s(22) * (p >> 13n) * (p >> 13n)) >> 25n
    b = (s(20) * p) >> 19n
    p = ((p + a + b) >> 8n) + (s(18) << 4n)
    return { fine, temperature: Number((fine * 5n + 128n) >> 8n) / 100, pressure: Number(p) / 256 / 100 }
  }
  function humidity(h, H1, raw, fine) {
    const signed = (hi, lo) => (hi > 127 ? hi - 256 : hi) * 16 + lo
    const [H2, H3, H4, H5, H6] = [(h[1] << 8) | h[0], h[2], signed(h[3], h[4] & 15), signed(h[5], h[4] >> 4), h[6]].map(BigInt)
    let v = fine - 76800n
    v = (((raw << 14n) - (H4 << 20n) - H5 * v + 16384n) >> 15n) * (((((((v * H6) >> 10n) * (((v * H3) >> 11n) + 32768n)) >> 10n) + 2097152n) * H2 + 8192n) >> 14n)
    v -= ((((v >> 15n) * (v >> 15n)) >> 7n) * BigInt(H1)) >> 4n
    return Number(v >> 12n) / 1024
  }

  test('the calibration gives the results of the example in Bosch’s datasheets', () => {
    const { read } = chip('bme280')
    const out = convert(read(0x88, 24), [415148 >> 12, (415148 >> 4) & 255, (415148 & 15) << 4, 519888 >> 12, (519888 >> 4) & 255, (519888 & 15) << 4])
    expect(out.temperature).toBe(25.08)
    expect(out.pressure).toBeCloseTo(1006.53, 1)
  })

  test.each([[25, 50, 1013.25], [-40, 5, 300], [-7.4, 100, 990], [85, 0, 1100], [21.37, 63.2, 850]])('%f degrees, %f %, %f hPa come out again', (temperature, moist, pressure) => {
    const { time, write, read } = chip('bme280', { temperature, humidity: moist, pressure })
    expect(read(0xd0, 1)).toEqual([0x60])
    write(0xf2, 0x01, 0xf4, 0x25)
    expect(read(0xf3, 1)).toEqual([8]) // it's busy for 8 ms
    time.s = 0.009
    expect([read(0xf3, 1)[0], read(0xf4, 1)[0] & 3]).toEqual([0, 0])
    const data = read(0xf7, 8)
    const out = convert(read(0x88, 24), data)
    expect(out.temperature).toBeCloseTo(temperature, 1)
    expect(Math.abs(out.pressure - pressure)).toBeLessThan(0.05)
    expect(Math.abs(humidity(read(0xe1, 7), read(0xa1, 1)[0], BigInt((data[6] << 8) | data[7]), out.fine) - moist)).toBeLessThan(0.1)
  })

  test('sleeps until the code asks, and measures again and again in normal mode', () => {
    const { c, time, write, read } = chip('bme280', { temperature: [[0, 20], [1, 30]] })
    const degrees = () => convert(read(0x88, 24), read(0xf7, 6)).temperature
    time.s = 0.5
    expect(read(0xfa, 3)).toEqual([0x80, 0, 0])
    expect(c.remarks()).toHaveLength(1)
    write(0xf4, 0x23)
    time.s = 0.9
    expect(degrees()).toBeCloseTo(20, 1)
    time.s = 1.1
    expect(degrees()).toBeCloseTo(30, 1)
    write(0xe0, 0xb6)
    expect(read(0xfa, 3)).toEqual([0x80, 0, 0])
  })

  test('the filter follows a jump slowly', () => {
    const { time, write, read } = chip('bme280', { temperature: [[0, 20], [1, 30]] })
    write(0xf5, 0x04 | (5 << 5), 0xf4, 0x23) // coefficient 2, a measurement each second
    time.s = 1.5
    expect(convert(read(0x88, 24), read(0xf7, 6)).temperature).toBeCloseTo(25, 0)
  })
})

describe('DS3231', () => {
  const at = (iso) => (c) => { c.clock = Date.parse(iso) }

  test('a new one starts in 2000 and says that its time means nothing', () => {
    const { time, read } = chip('ds3231')
    expect(read(0x00, 7)).toEqual([0, 0, 0, 1, 1, 1, 0])
    expect(read(0x0e, 2)).toEqual([0x1c, 0x88])
    time.s = 61.5
    expect(read(0x00, 2)).toEqual([1, 1])
  })

  test('a set one goes over the end of a leap February', () => {
    const { time, read } = chip('ds3231', {}, at('2024-02-28T23:59:58Z'))
    expect(read(0x00, 7)).toEqual([0x58, 0x59, 0x23, 3, 0x28, 2, 0x24]) // a Wednesday
    time.s = 2.1
    expect(read(0x00, 7)).toEqual([0, 0, 0, 4, 0x29, 2, 0x24])
    expect(read(0x0f, 1)[0] & 0x80).toBe(0)
  })

  test('is set by code, in 24 or 12 hours, and only clearing the flag clears it', () => {
    const { time, write, read } = chip('ds3231')
    time.s = 3.7
    write(0x00, 0x30, 0x59, 0x71, 5, 0x31, 0x12, 0x26) // 11:59:30 pm
    time.s = 4.6
    expect(read(0x00, 7)).toEqual([0x30, 0x59, 0x71, 5, 0x31, 0x12, 0x26]) // writing the seconds starts a new one
    time.s = 33.8
    expect(read(0x00, 7)).toEqual([0, 0, 0x52, 6, 1, 1, 0x27])
    write(0x0f, 0x00)
    expect(read(0x0f, 1)).toEqual([0])
    write(0x0f, 0x80)
    expect(read(0x0f, 1)).toEqual([0])
  })

  test('alarms raise their flags', () => {
    const { time, write, read } = chip('ds3231', {}, at('2026-05-01T06:59:50Z'))
    write(0x07, 0x05, 0x00, 0x07, 0x80, 0x00, 0x07, 0x80) // 07:00:05 each day, and 07:00 each day
    time.s = 9.9
    expect(read(0x0f, 1)[0] & 3).toBe(0)
    time.s = 10.1
    expect(read(0x0f, 1)[0] & 3).toBe(2)
    time.s = 15.1
    expect(read(0x0f, 1)[0] & 3).toBe(3)
    write(0x0f, 0x00)
    time.s = 20
    expect(read(0x0f, 1)[0] & 3).toBe(0)
  })

  test('measures its temperature every 64 s or when asked', () => {
    const { time, write, read } = chip('ds3231', { temperature: [[0, 25.25], [1, -10.5]] })
    expect(read(0x11, 2)).toEqual([25, 0x40]) // the example of the datasheet
    time.s = 2
    expect(read(0x11, 2)).toEqual([25, 0x40])
    write(0x0e, 0x3c)
    expect(read(0x0e, 1)[0] & 0x20).toBe(0x20)
    time.s = 2.3
    expect(read(0x0e, 1)[0] & 0x20).toBe(0)
    expect(read(0x11, 2)).toEqual([0xf5, 0x80])
  })
})

describe('AS5600', () => {
  const word = ([high, low]) => (high << 8) | low
  test('gives the angle, again and again', () => {
    const { c, read } = chip('as5600', { angle: 90 })
    expect(word(read(0x0c, 2))).toBe(1024)
    c.begin(false); c.write(0x0e); c.begin(true)
    expect([c.read(), c.read(), c.read(), c.read()]).toEqual([4, 0, 4, 0])
    expect(read(0x0b, 1)).toEqual([0x20])
  })
  test('spreads a smaller range over all its steps', () => {
    const { write, read } = chip('as5600', { angle: 90 })
    write(0x01, 0x02, 0x00) // from 45 degrees
    write(0x05, 0x04, 0x00) // over 90 degrees
    expect(word(read(0x0e, 2))).toBe(2048)
    expect(word(read(0x0c, 2))).toBe(1024)
  })
})

describe('MAX7219', () => {
  const send = (chips, ...words) => {
    for (const c of chips) c.select(false)
    for (const w of words) for (let i = 15; i >= 0; i--) {
      const bits = chips.map((_, k) => (k ? chips[k - 1].out : (w >> i) & 1))
      chips.forEach((c, k) => c.shift(bits[k]))
    }
    for (const c of chips) c.select(true)
  }
  test('shows rows once it is awake, with brightness, letters and test', () => {
    const { c } = chip('max7219')
    for (const w of [0x0b07, 0x01ff, 0x0281]) send([c], w)
    expect(c.picture().light).toBe(0)
    expect(c.remarks()[0]).toContain('0x0C')
    send([c], 0x0c01)
    expect([...c.picture().rows]).toEqual([0xff, 0x81, 0, 0, 0, 0, 0, 0])
    expect(c.picture().light).toBe(1 / 32)
    send([c], 0x0a0f); send([c], 0x0901); send([c], 0x0188)
    expect(c.picture()).toMatchObject({ light: 31 / 32 })
    expect(c.picture().rows[0]).toBe(0xff) // an 8 with its dot
    send([c], 0x0b00); expect([...c.picture().rows.slice(0, 2)]).toEqual([0xff, 0])
    send([c], 0x0f01); expect([...c.picture().rows]).toEqual(new Array(8).fill(0xff))
  })
  test('several in a row pass the bits on', () => {
    const [a, b] = [chip('max7219').c, chip('max7219').c]
    send([a, b], 0x0c01, 0x0c01); send([a, b], 0x0155, 0x0000)
    expect([a.picture().rows[0], b.picture().rows[0]]).toEqual([0, 0x55])
  })
})
