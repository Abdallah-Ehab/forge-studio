// What all emulated parts have in common. See `devices.mjs`.

/** What is the same for all of them. `now` gives the time in seconds. */
export class Chip {
  powered = false
  changed = false
  /** Points [time, value] of everything it measures. A value stays until the next point. */
  values = {}

  /** `settings` are the parameters of the part that the chip needs, such as its number of pixels. */
  constructor(now, settings = {}) { this.now = now; this.settings = settings }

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

/**
 * A chip with signals of its own. `buses.mjs` tells it each new level of its lines, and gives it these two:
 *   drive(line, level)   pull a line to 0 or 1, or let it go with null
 *   at(time, act)        do something later, unless its power goes off before
 * It calls `moved(name)` when somebody changes the value `name`, such as a pressed key.
 */
export class LineChip extends Chip {
  /** How often the code asked it for something, and how often it answered. */
  calls = 0
  answers = 0
  drive = () => {}
  at = () => {}
  level() {}
  moved() {}
}

/** A chip whose first written byte chooses a register. The next bytes go to that one and those after it. */
export class RegisterChip extends Chip {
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
