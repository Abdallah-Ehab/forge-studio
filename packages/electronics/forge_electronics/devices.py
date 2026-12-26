"""Parts that talk to a microcontroller over I2C, SPI or signals of their own, and whether a circuit connects
them well enough.

`DEVICES` says how each part is connected and what it measures. What the chip itself does is in
`apps/web/emulator/devices.mjs`, under the name `chip`.
"""

import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Literal

from forge_core.errors import ValidationFailed
from forge_core.schemas import Circuit, Component, ComponentInstance, Net, PinId, Ref
from forge_parts import get_part
from forge_parts.own import base_of

from forge_electronics.circuit import param, quantity

MAX_SERIES_OHM = 1e3
"""A resistor in a signal wire up to this value still lets the signal through."""
MAX_PULL_UP_OHM = 20e3
"""I2C allows a rise time of 1 us, which is 0.85 x R x C. That is 60 pF with this value: two parts and short
wires. The pull-ups inside an ATmega328P have 20 to 50 kohm, so they aren't enough."""
SDA, SCL = 18, 19
"""A4 and A5 of an Arduino Uno or Nano, the only pins that its I2C hardware can use."""


KEYPAD = ("1", "2", "3", "A", "4", "5", "6", "B", "7", "8", "9", "C", "*", "0", "#", "D")
"""Row by row."""
REMOTE = ("Power", "Menu", "Test", "Plus", "Back", "Previous", "Play", "Next", "Minus", "C", *"0123456789")


@dataclass(frozen=True)
class Reading:
    """Something that a part measures or that somebody does with it. Its value is the parameter `name`."""

    name: str
    label: str
    unit: str = ""
    low: float = 0
    high: float = 1
    kind: Literal["slider", "button", "keys"] = "slider"
    keys: tuple[str, ...] = ()
    step: float | None = None
    logarithmic: bool = False


KNOBS: dict[str, tuple[Reading, ...]] = {
    "photoresistor-gl5528": (Reading("light", "Light", "lx", 0.1, 20_000, logarithmic=True),),
    "thermistor-ntc-10k": (Reading("temperature", "Temperature", "degC", -20, 100),),
    "tmp36": (Reading("temperature", "Temperature", "degC", -40, 125),),
    "soil-moisture-v1.2": (Reading("moisture", "How wet the soil is", "percent", 0, 100),),
    "tcrt5000-module": (
        Reading("darkness", "How dark the floor is", "percent", 0, 100),
        Reading("threshold", "Screw on the board, for DO", "percent", 5, 90),
    ),
    "joystick-ky-023": (
        Reading("x", "Left and right"),
        Reading("y", "Up and down"),
        Reading("pressed", "Button", kind="button"),
    ),
}
"""Parts whose voltage or resistance follows from this, so that the circuit simulation needs no help."""


Look = Literal["dots", "pixels", "ring", "digits", "lamp", "sound"]
"""How to draw what a part shows. dots: one colour, on or off. pixels, ring: each with a colour of its own."""


@dataclass(frozen=True)
class Device:
    chip: str
    title: str
    """What it is, for a sentence: "the display"."""
    supplies: Mapping[PinId, tuple[float, float] | None]
    """Its supply pins with their voltages; one of them is enough. None: as the part's `supply_voltage`."""
    sda: PinId = ""
    scl: PinId = ""
    address_pin: PinId = ""
    """On ground, this pin lowers the address by one."""
    high_pin: PinId = ""
    """This pin must not be on ground, or I2C is off."""
    din: PinId = ""
    clk: PinId = ""
    cs: PinId = ""
    dout: PinId = ""
    ground: PinId = "GND"
    readings: tuple[Reading, ...] = ()
    screen: tuple[int, int] | None = None
    colour: str = ""
    clock: bool = False
    up: Mapping[PinId, int] = field(default_factory=dict)
    """Pins that raise the address by this much when they are at a supply."""
    lines: Mapping[str, PinId] = field(default_factory=dict)
    """Signals of its own: a name for `devices.mjs`, and the pin."""
    heard: tuple[str, ...] = ()
    """Those of `lines` that code reads. It writes the others."""
    enough: tuple[tuple[str, ...], ...] = ()
    """At least one line of each group has to be connected. Empty: all of `lines`."""
    pulled: tuple[str, ...] = ()
    """Lines that a resistor on the part's own board pulls up, if it has the parameter `data_pull_up`."""
    needs_pull_up: bool = False
    """Its lines only work with a pull-up resistor, on its board or outside."""
    settings: tuple[str, ...] = ()
    """Parameters that `devices.mjs` needs to know."""
    levels: tuple[PinId, ...] = ()
    """Pins of which it needs to know whether they are at a supply."""
    look: Look = "dots"
    outputs: tuple[PinId, ...] = ()
    """Pins that the chip drives in the circuit, as its code or a person says."""
    inputs: Mapping[str, tuple[PinId, bool | None]] = field(default_factory=dict)
    """Pins of which only the level counts: a name for `devices.mjs`, the pin, and its level when nothing is
    connected to it. None: something has to be connected."""
    wants: str = "16 bits, and then CS from low to high"
    """SPI: what a complete message is."""
    next_part: bool = False
    """Several can be in a row: the line `din` of one at the pin `dout` of the one before."""

    @property
    def on_spi(self) -> bool:
        return bool(self.cs)


DEVICES: dict[str, Device] = {
    "oled-ssd1306-128x64-generic": Device(
        "ssd1306", "OLED display", {"VCC": None}, sda="SDA", scl="SCL", screen=(128, 64), colour="white"
    ),
    "adafruit-2652": Device(
        "bme280", "weather sensor", {"VIN": None}, sda="SDI", scl="SCK", address_pin="SDO", high_pin="CS",
        readings=(
            Reading("temperature", "Temperature", "degC", -40, 85),
            Reading("humidity", "Humidity", "percent", 0, 100),
            Reading("pressure", "Air pressure", "hPa", 300, 1100),
        ),
    ),
    "adafruit-3013": Device(
        "ds3231", "clock", {"VIN": None}, sda="SDA", scl="SCL", clock=True,
        readings=(Reading("temperature", "Temperature", "degC", -40, 85),),
    ),
    "as5600": Device(
        "as5600", "angle sensor", {"VDD3V3": None, "VDD5V": (4.5, 5.5)}, sda="SDA", scl="SCL",
        readings=(Reading("angle", "Angle of the magnet", "deg", 0, 360),),
    ),
    "led-matrix-max7219-8x8-generic": Device(
        "max7219", "LED matrix", {"VCC": None}, din="DIN", clk="CLK", cs="CS", dout="DOUT", screen=(8, 8),
        colour="red",
    ),
    "lcd-1602-i2c": Device(
        "lcd1602", "LCD", {"VCC": None}, sda="SDA", scl="SCL", screen=(96, 18), colour="lcd"
    ),
    "mpu6050-gy-521": Device(
        "mpu6050", "motion sensor", {"VCC": None}, sda="SDA", scl="SCL", up={"AD0": 1},
        readings=(
            Reading("acceleration_x", "Acceleration in x, in g", low=-2, high=2),
            Reading("acceleration_y", "Acceleration in y, in g", low=-2, high=2),
            Reading("acceleration_z", "Acceleration in z, in g", low=-2, high=2),
            Reading("rotation_x", "Rotation about x", "deg/s", -250, 250),
            Reading("rotation_y", "Rotation about y", "deg/s", -250, 250),
            Reading("rotation_z", "Rotation about z", "deg/s", -250, 250),
            Reading("temperature", "Temperature", "degC", -40, 85),
        ),
    ),
    "adafruit-815": Device(
        "pca9685", "servo driver", {"VCC": None}, sda="SDA", scl="SCL", inputs={"oe": ("OE", False)},
        outputs=tuple(f"PWM{n}" for n in range(16)),
    ),
    "sn74hc595n": Device(
        "hc595", "shift register", {"VCC": None}, din="SER", clk="SRCLK", cs="RCLK", dout="QH'",
        inputs={"oe": ("OE", None), "mr": ("SRCLR", None)}, outputs=tuple(f"Q{x}" for x in "ABCDEFGH"),
        wants="8 bits, and then RCLK from low to high",
    ),
    "at24c32": Device(
        "at24c32", "memory chip", {"VCC": None}, sda="SDA", scl="SCL", up={"A0": 1, "A1": 2, "A2": 4},
        levels=("WP",),
    ),
    "hc-sr04": Device(
        "hcsr04", "distance sensor", {"VCC": None}, lines={"trig": "TRIG", "echo": "ECHO"}, heard=("echo",),
        readings=(Reading("distance", "Distance", "cm", 2, 450),),
    ),
    "dht11-module-generic": Device(
        "dht11", "temperature and humidity sensor", {"VCC": None}, lines={"data": "DATA"}, heard=("data",),
        pulled=("data",), needs_pull_up=True,
        readings=(
            Reading("temperature", "Temperature", "degC", 0, 50),
            Reading("humidity", "Humidity", "percent", 20, 90),
        ),
    ),
    "dht22-am2302": Device(
        "dht22", "temperature and humidity sensor", {"VCC": None}, lines={"data": "DATA"}, heard=("data",),
        pulled=("data",), needs_pull_up=True,
        readings=(
            Reading("temperature", "Temperature", "degC", -40, 80),
            Reading("humidity", "Humidity", "percent", 0, 100),
        ),
    ),
    "ds18b20": Device(
        "ds18b20", "temperature sensor", {"VDD": None}, lines={"dq": "DQ"}, heard=("dq",), needs_pull_up=True,
        readings=(Reading("temperature", "Temperature", "degC", -55, 125),),
    ),
    "ir-receiver-tsop38238": Device(
        "irreceiver", "infrared receiver", {"VS": None}, lines={"out": "OUT"}, heard=("out",),
        readings=(Reading("key", "Button on the remote", kind="keys", keys=REMOTE),),
    ),
    "flysky-fs-ia6b": Device(
        "ppmreceiver", "radio receiver", {"VCC": None}, lines={"ppm": "PPM"}, heard=("ppm",),
        readings=(
            Reading("roll", "Right stick, left and right", "percent", -100, 100),
            Reading("pitch", "Right stick, down and up", "percent", -100, 100),
            Reading("throttle", "Left stick, from the bottom up", "percent", 0, 100),
            Reading("yaw", "Left stick, left and right", "percent", -100, 100),
            Reading("switch_a", "Switch A", "percent", 0, 100, step=100),
            Reading("knob", "Knob", "percent", 0, 100),
        ),
    ),
    "rotary-encoder-ky-040": Device(
        "encoder", "rotary encoder", {"+5V": None}, lines={"clk": "CLK", "dt": "DT", "sw": "SW"},
        heard=("clk", "dt", "sw"), pulled=("clk", "dt"), enough=(("clk", "dt", "sw"),),
        readings=(
            Reading("position", "Clicks clockwise", low=-40, high=40, step=1),
            Reading("pressed", "Button", kind="button"),
        ),
    ),
    "keypad-4x4": Device(
        "keypad", "keypad", {}, ground="",
        lines={f"{side}{n}": f"{side.upper()}{n}" for side in "rc" for n in range(1, 5)},
        heard=("c1", "c2", "c3", "c4"),
        enough=(("r1", "r2", "r3", "r4"), ("c1", "c2", "c3", "c4")),
        readings=(Reading("key", "Key", kind="keys", keys=KEYPAD),),
    ),
    "ws2812b-strip-8": Device(
        "ws2812", "LED strip", {"5V": None}, lines={"din": "DIN"}, dout="DOUT", next_part=True,
        settings=("pixels",), look="pixels", colour="any",
    ),
    "ws2812b-ring-12": Device(
        "ws2812", "LED ring", {"5V": None}, lines={"din": "DIN"}, dout="DOUT", next_part=True,
        settings=("pixels",), look="ring", colour="any",
    ),
    "tm1637-4-digit": Device(
        "tm1637", "digit display", {"VCC": None}, lines={"clk": "CLK", "dio": "DIO"},
        pulled=("clk", "dio"), screen=(4, 1), look="digits", colour="red",
    ),
    "buzzer-passive-cem-1203": Device(
        "buzzer", "buzzer", {}, ground="", lines={"in": "+"}, look="sound"
    ),
}  # fmt: skip


def driven_pins(part: Component) -> set[PinId]:
    """The pins that code or a person can make high or low: those of controllers, and the outputs of chips
    such as a shift register."""
    if part.category == "mcu":
        return {p.id for p in part.pins if p.kind == "bidirectional"}
    device = DEVICES.get(base_of(part.id))
    return {*device.outputs} if device else set()


@dataclass(frozen=True)
class Seen:
    """A part that shows or sounds something by its current alone, which the circuit simulation knows."""

    title: str
    look: Look
    pins: tuple[PinId, ...]
    full_a: float
    """The current of one pin at which it is as bright as it gets here."""
    colour: str = "any"


SEEN: dict[str, Seen] = {
    "seven-segment-sc56-11ewa": Seen("digit", "digits", tuple("ABCDEFG") + ("DP",), 0.01, "red"),
    "kingbright-wp154a4": Seen("RGB LED", "lamp", ("R", "G", "B"), 0.02),
    "buzzer-active-tmb12a05": Seen("buzzer", "sound", ("+",), 0.03),
}


@dataclass
class Attached:
    """A part of a circuit that can talk to a microcontroller."""

    ref: Ref
    device: Device
    address: int | None = None
    pins: dict[str, int] = field(default_factory=dict)
    """The board's pin for each signal of SPI (din, clk, cs) or of `Device.lines`, by its number in code."""
    held: set[str] = field(default_factory=set)
    """Those of `Device.lines` that are high while nobody uses them, because a resistor pulls them up."""
    inputs: dict[str, tuple[int | None, bool]] = field(default_factory=dict)
    """For each of `Device.inputs`: the board's pin that leads there, and its level without it."""
    after: Ref | None = None
    """The part whose output leads to din."""
    supply: tuple[str, str, float, float] | None = None
    """Its supply net, its ground net, and the lowest and highest voltage."""
    settings: dict[str, float | bool] = field(default_factory=dict)
    """What the chip has to know about its part: values of `Device.settings` and `Device.levels`."""
    problem: str | None = None
    """Why it can't answer, in words, if the circuit alone shows that."""


def address_of(instance: ComponentInstance, part: Component) -> int | None:
    """The 7-bit address without its address pin, from the parameter `i2c_address`, such as 0x3C."""
    text = param(instance, part, "i2c_address")
    if text is None:
        return None
    try:
        address = int(str(text), 0)
    except ValueError:
        address = -1
    if not 8 <= address <= 0x77:
        raise ValidationFailed(f"{instance.ref}: i2c_address must be 0x08 to 0x77, not {text!r}")
    return address


class _Wiring:
    def __init__(self, circuit: Circuit, board: Ref, pins: Mapping[PinId, int]) -> None:
        self.circuit, self.board = circuit, board
        self.parts = {c.ref: (c, get_part(c.component_id)) for c in circuit.components}
        self.nets: dict[tuple[Ref, PinId], Net] = {(p.ref, p.pin): n for n in circuit.nets for p in n.pins}
        self.numbers = pins
        self.ends: dict[str, list[tuple[Ref, str, float]]] = {}
        """Resistors at each net: the resistor, the net behind it and its value."""
        for c, part in self.parts.values():
            a, b = (self.nets.get((c.ref, p.id)) for p in c.pins) if len(c.pins) == 2 else (None, None)
            if a and b and a.name != b.name and part.spice and part.spice.name == "R":
                ohms = quantity(c, part, "value", "ohm") or 0.0
                self.ends.setdefault(a.name, []).append((c.ref, b.name, ohms))
                self.ends.setdefault(b.name, []).append((c.ref, a.name, ohms))
        self.by_name = {n.name: n for n in circuit.nets}

    def supplied(self, name: str) -> bool:
        kinds = {k.kind for p in self.by_name[name].pins for k in self.parts[p.ref][1].pins if k.id == p.pin}
        return self.by_name[name].kind == "power" or "power_out" in kinds

    def grounded(self, name: str) -> bool:
        return self.by_name[name].kind == "ground"

    def line(self, ref: Ref, pin: PinId) -> set[str]:
        """The nets of a signal, also behind small resistors."""
        net = self.nets.get((ref, pin))
        if net is None:
            return set()
        found, todo = {net.name}, [net.name]
        while todo:
            for _, name, ohms in self.ends.get(todo.pop(), []):
                if ohms <= MAX_SERIES_OHM and name not in found and not self.supplied(name):
                    if not self.grounded(name):
                        found.add(name)
                        todo.append(name)
        return found

    def number(self, ref: Ref, pin: PinId) -> int | None:
        """The board's pin at the other end."""
        return self.pin_on(self.line(ref, pin))

    def pin_on(self, line: set[str]) -> int | None:
        return next(
            (
                n
                for p, n in self.numbers.items()
                if (net := self.nets.get((self.board, p))) and net.name in line
            ),
            None,
        )

    def pulled_up(self, line: set[str]) -> bool:
        """Whether resistors to a supply, on this wire or in a module on it, are strong enough together."""
        share = sum(
            1 / max(ohms, 1.0)
            for name in line
            for _, other, ohms in self.ends.get(name, [])
            if other not in line and self.supplied(other)
        )
        for ref, (c, part) in self.parts.items():
            device = DEVICES.get(base_of(part.id))
            if device is None:
                continue
            for name, pins in (
                ("bus_pull_up", (device.sda, device.scl)),
                ("data_pull_up", [device.lines[role] for role in device.pulled]),
            ):
                own = quantity(c, part, name, "ohm")
                if own and any((n := self.nets.get((ref, p))) and n.name in line for p in pins):
                    share += 1 / own
        return share >= 1 / MAX_PULL_UP_OHM * (1 - 1e-9)

    def rest(self, ref: Ref, pin: PinId) -> bool | None:
        """The level that wires and resistors give this pin. None if they don't."""
        nets = self.line(ref, pin)
        for name in [*nets, *(other for at in nets for _, other, _ in self.ends.get(at, []))]:
            if self.grounded(name) or self.supplied(name):
                return self.supplied(name)
        return None

    def ends_at_supply(self, ref: Ref, pin: PinId) -> bool:
        """Whether this pin is at ground or a supply, perhaps through a small resistor."""
        nets = self.line(ref, pin)
        beyond = {name for at in nets for _, name, ohms in self.ends.get(at, []) if ohms <= MAX_SERIES_OHM}
        return any(self.grounded(n) or self.supplied(n) for n in nets | beyond)

    def switched_by(self, ref: Ref, pin: PinId) -> int | None:
        """The board's pin that switches the transistor between this pin and ground."""
        line = self.line(ref, pin)
        for other, (_, part) in self.parts.items():
            for out, control, low in (("C", "B", "E"), ("D", "G", "S")):
                nets = [self.nets.get((other, p)) for p in (out, control, low)]
                if part.category != "semiconductor" or not all(nets):
                    continue
                at, driven, down = (n.name for n in nets if n)
                if at in line and self.grounded(down):
                    behind = {driven, *(name for _, name, ohms in self.ends.get(driven, []) if ohms <= 1e5)}
                    return self.pin_on({n for n in behind if not self.grounded(n) and not self.supplied(n)})
        return None


def attached(circuit: Circuit, board: Ref, pins: Mapping[PinId, int]) -> list[Attached]:
    """Every part of `DEVICES` in the circuit, seen from one board. `pins` gives the number of each pin of the
    board in code, with 14 for A0."""
    wiring = _Wiring(circuit, board, pins)
    out: list[Attached] = []
    for ref, (instance, part) in wiring.parts.items():
        device = DEVICES.get(base_of(part.id))
        if device is None:
            continue
        found = Attached(ref, device)
        out.append(found)
        found.problem = _power(wiring, found, instance, part)
        for name in device.settings:
            value = param(instance, part, name)
            if isinstance(value, (int, float)):
                found.settings[name] = value
        for pin in device.levels:
            net = wiring.nets.get((ref, pin))
            found.settings[pin] = bool(net and wiring.supplied(net.name))
        if device.sda:
            found.address = address_of(instance, part)
            low = wiring.nets.get((ref, device.address_pin))
            if low and low.kind == "ground" and found.address is not None:
                found.address &= ~1
            for pin, more in device.up.items():
                net = wiring.nets.get((ref, pin))
                if net and wiring.supplied(net.name) and found.address is not None:
                    found.address |= more
            found.problem = found.problem or _on_i2c(wiring, found, device) or _levels(wiring, found)
            continue
        if device.look == "sound":
            found.problem = _buzzer(wiring, found)
            continue
        spi = {"din": device.din, "clk": device.clk, "cs": device.cs}
        signals = spi if device.on_spi else device.lines
        for role, pin in signals.items():
            number = wiring.number(ref, pin)
            if number is not None:
                found.pins[role] = number
            if role in device.lines and wiring.pulled_up(wiring.line(ref, pin)):
                found.held.add(role)
        for other, (_, theirs) in wiring.parts.items():
            source = DEVICES.get(base_of(theirs.id))
            if source and source.chip == device.chip and source.dout and other != ref:
                net = wiring.nets.get((other, source.dout))
                if net and net.name in wiring.line(ref, signals["din"]):
                    found.after = other
        there = {*found.pins, *(["din"] if found.after else [])}
        missing = [signals[role] for role in signals if role not in there]
        if device.enough:
            missing = [signals[g[0]] for g in device.enough if not there & {*g}]
        found.problem = found.problem or _levels(wiring, found)
        if missing:
            found.problem = found.problem or f"Its {_and(missing)} {_lead(missing)} to no pin of {board}."
        elif device.needs_pull_up and not found.held:
            pin = next(iter(device.lines.values()))
            found.problem = found.problem or (
                f"{pin} has no pull-up resistor. Put 4.7 kohm from it to the supply. The one inside the "
                "board's chip (INPUT_PULLUP) is too weak to rely on."
            )
    return out


def _levels(wiring: _Wiring, found: Attached) -> str | None:
    """Look where `Device.inputs` lead. Such a pin must not be open, unless its board takes care of it."""
    for name, (pin, open_level) in found.device.inputs.items():
        number, level = wiring.number(found.ref, pin), wiring.rest(found.ref, pin)
        if number is None and level is None and open_level is None:
            return (
                f"Its {pin} isn't connected, so the chip does what it likes. Connect OE to ground and SRCLR "
                "to the supply, or either of them to a pin."
            )
        found.inputs[name] = number, bool(open_level if level is None else level)
    return None


def _buzzer(wiring: _Wiring, found: Attached) -> str | None:
    """Find the pin that plays notes on it: directly, or through a transistor that switches its minus side."""
    first, second = (p.id for p in wiring.parts[found.ref][0].pins)
    for pin, other in ((first, second), (second, first)):
        if wiring.ends_at_supply(found.ref, other):
            number = wiring.number(found.ref, pin)
            if number is None:
                number = wiring.switched_by(found.ref, pin)
            if number is not None:
                found.pins["in"] = number
                return None
    return (
        f"No pin of {wiring.board} plays notes on it. Connect one leg to a pin, or to a transistor that a "
        "pin switches, and the other one to ground or the supply."
    )


def _and(words: list[str]) -> str:
    return " and ".join(filter(None, [", ".join(words[:-1]), words[-1]]))


def _lead(words: list[str]) -> str:
    return "lead" if len(words) > 1 else "leads"


def _power(wiring: _Wiring, found: Attached, instance: ComponentInstance, part: Component) -> str | None:
    ref, device = found.ref, found.device
    if not device.supplies:
        return None
    ground = wiring.nets.get((ref, device.ground))
    boards = [
        n
        for p in wiring.parts[wiring.board][0].pins
        if p.kind == "ground" and (n := wiring.nets.get((wiring.board, p.id)))
    ]
    if ground is None or len(ground.pins) < 2:
        return f"Its {device.ground} isn't connected."
    if ground.name not in {n.name for n in boards}:
        return f"Its {device.ground} isn't on the same ground as {wiring.board}."
    supplies = [
        (net.name, limits)
        for pin, limits in device.supplies.items()
        if (net := wiring.nets.get((ref, pin))) and len(net.pins) > 1
    ]
    if not supplies:
        return f"Its supply pin {' or '.join(device.supplies)} isn't connected."
    # A chip with two of them, for two voltages, gets the lower one on both.
    name, limits = supplies[0] if len({name for name, _ in supplies}) == 1 else supplies[-1]
    low, high = limits or (
        quantity(instance, part, "supply_voltage_min", "V") or 0.0,
        quantity(instance, part, "supply_voltage_max", "V") or math.inf,
    )
    found.supply = name, ground.name, low, high
    return None


def _on_i2c(wiring: _Wiring, found: Attached, device: Device) -> str | None:
    ref, board = found.ref, wiring.board
    if device.high_pin and (net := wiring.nets.get((ref, device.high_pin))) and net.kind == "ground":
        return f"Its {device.high_pin} is on ground, which turns I2C off. Leave it open."
    code = {n: p for p, n in wiring.numbers.items()}
    want = {device.sda: SDA, device.scl: SCL}
    numbers = {pin: wiring.number(ref, pin) for pin in want}
    if numbers == {device.sda: SCL, device.scl: SDA}:
        return (
            f"SDA and SCL are swapped: {device.sda} must go to {code[SDA]} and {device.scl} to {code[SCL]}."
        )
    wrong = [
        f"{pin} {'leads to ' + code[n] if n is not None else 'is not connected to ' + board}, "
        f"but I2C needs {code.get(number, 'another pin')}"
        for pin, number in want.items()
        if (n := numbers[pin]) != number
    ]
    if wrong:
        return f"{'; '.join(wrong)}."
    weak = [pin for pin in want if not wiring.pulled_up(wiring.line(ref, pin))]
    if weak:
        return (
            f"{_and(weak)} {'have' if len(weak) > 1 else 'has'} no pull-up resistor. Put 4.7 kohm from "
            f"{'each of them' if len(weak) > 1 else 'it'} to the supply. The ones inside the board's chip, "
            "which Wire turns on, are too weak to rely on."
        )
    return None


def loud_pins(parts: list[Attached]) -> set[int]:
    """The pins of buzzers. Their pulses are too many, but the first ones tell what current they cause."""
    return {number for p in parts if p.device.look == "sound" for number in p.pins.values()}


def quiet_pins(circuit: Circuit, board: Ref, pins: Mapping[PinId, int], parts: list[Attached]) -> set[int]:
    """The board's pins that lead to parts with fast signals and nothing else, so that no other part feels
    each pulse."""
    wiring = _Wiring(circuit, board, pins)
    refs = {p.ref for p in parts if p.pins} | {board}
    used = {number for p in parts for number in p.pins.values()}
    used |= {number for p in parts if p.pins for number, _ in p.inputs.values() if number is not None}

    def alone(pin: PinId) -> bool:
        for name in wiring.line(board, pin):
            resistors = {ref: other for ref, other, _ in wiring.ends.get(name, [])}
            for p in wiring.by_name[name].pins:
                if p.ref in refs:
                    continue
                if p.ref not in resistors:
                    return False
        # A larger resistor may lead to something else.
        line = wiring.line(board, pin)
        beyond = {other for name in line for _, other, _ in wiring.ends.get(name, [])} - line
        return all(wiring.supplied(n) or wiring.grounded(n) for n in beyond)

    return {number for pin, number in pins.items() if number in used and alone(pin)}
