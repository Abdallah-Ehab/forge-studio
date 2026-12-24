"""Parts that talk to a microcontroller over I2C or SPI, and whether a circuit connects them well enough.

`DEVICES` says how each part is connected and what it measures. What the chip itself does is in
`apps/web/emulator/devices.mjs`, under the name `chip`.
"""

import math
from collections.abc import Mapping
from dataclasses import dataclass, field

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


@dataclass(frozen=True)
class Reading:
    """Something that a part measures. The value that it has in a run is the parameter `name`."""

    name: str
    label: str
    unit: str
    low: float
    high: float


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
}  # fmt: skip


@dataclass
class Attached:
    """A part of a circuit that can talk to a microcontroller."""

    ref: Ref
    device: Device
    address: int | None = None
    pins: dict[str, int] = field(default_factory=dict)
    """SPI: the board's pin for din, clk and cs, by its number in code."""
    after: Ref | None = None
    """SPI: the part whose output leads to din."""
    supply: tuple[str, str, float, float] | None = None
    """Its supply net, its ground net, and the lowest and highest voltage."""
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
        line = self.line(ref, pin)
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
            own = quantity(c, part, "bus_pull_up", "ohm")
            if (
                device
                and own
                and any((n := self.nets.get((ref, p))) and n.name in line for p in (device.sda, device.scl))
            ):
                share += 1 / own
        return share >= 1 / MAX_PULL_UP_OHM * (1 - 1e-9)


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
        if device.sda:
            found.address = address_of(instance, part)
            low = wiring.nets.get((ref, device.address_pin))
            if low and low.kind == "ground" and found.address is not None:
                found.address &= ~1
            found.problem = found.problem or _on_i2c(wiring, found, device)
        else:
            for role, pin in (("din", device.din), ("clk", device.clk), ("cs", device.cs)):
                number = wiring.number(ref, pin)
                if number is not None:
                    found.pins[role] = number
            for other, (_, theirs) in wiring.parts.items():
                source = DEVICES.get(base_of(theirs.id))
                if source and source.dout and other != ref:
                    net = wiring.nets.get((other, source.dout))
                    if net and net.name in wiring.line(ref, device.din):
                        found.after = other
            missing = [
                pin
                for role, pin in (("din", device.din), ("clk", device.clk), ("cs", device.cs))
                if role not in found.pins and not (role == "din" and found.after)
            ]
            if missing:
                found.problem = found.problem or f"Its {_and(missing)} {_lead(missing)} to no pin of {board}."
    return out


def _and(words: list[str]) -> str:
    return " and ".join(filter(None, [", ".join(words[:-1]), words[-1]]))


def _lead(words: list[str]) -> str:
    return "lead" if len(words) > 1 else "leads"


def _power(wiring: _Wiring, found: Attached, instance: ComponentInstance, part: Component) -> str | None:
    ref, device = found.ref, found.device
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


def quiet_pins(circuit: Circuit, board: Ref, pins: Mapping[PinId, int], parts: list[Attached]) -> set[int]:
    """The board's pins that lead to SPI parts and nothing else, so that no other part feels each pulse."""
    wiring = _Wiring(circuit, board, pins)
    refs = {p.ref for p in parts if p.device.din} | {board}
    used = {number for p in parts for number in p.pins.values()}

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
