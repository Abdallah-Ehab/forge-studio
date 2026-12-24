"""The programs of the project's microcontrollers: an Arduino sketch per board, `firmware/<ref>/<ref>.ino`.

Forge stores and explains them, and can check that they compile. `coderuns` runs them.
"""

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated

from forge_core.errors import Conflict, NotFound, ValidationFailed
from forge_core.event_types import FirmwareChanged
from forge_core.files import write_text_atomic
from forge_core.schemas import (
    Circuit,
    Component,
    ComponentCategory,
    ComponentInstance,
    Model,
    PinRef,
    Ref,
    RelPath,
)
from forge_core.store import ProjectStore
from forge_core.units import Quantity
from forge_electronics.devices import SCL, SDA, Attached, attached
from forge_parts import get_part
from pydantic import Field

from forge_tools.arduino import CodeCheck, compile_sketch
from forge_tools.bench import shown_circuit
from forge_tools.registry import ToolContext, tool

MAX_CODE = 200_000  # characters; the flash of these boards holds far less
_FOLDER = "firmware"
_SAFE = re.compile(r"[A-Za-z0-9_-]+")  # a ref may hold characters that a path can't


@dataclass(frozen=True)
class Board:
    """How a board is called in the Arduino IDE, and its pins in code."""

    ide_name: str
    numbered: str = ""  # "IO" means that IO25 is 25 in code
    named: dict[str, str] = field(default_factory=dict)
    compiler_name: str | None = None  # for arduino-cli; None if Forge wasn't tried with it

    def in_code(self, pin: str) -> str | None:
        if pin in self.named:
            return self.named[pin]
        match = re.fullmatch(rf"{self.numbered}(\d+)", pin) if self.numbered else None
        return match[1] if match else None


_UNO_PINS = {f"A{n}": f"A{n}" for n in range(8)}
BOARDS = {
    "arduino-uno-r3": Board("Arduino Uno", "D", _UNO_PINS, "arduino:avr:uno"),
    "arduino-nano": Board("Arduino Nano", "D", _UNO_PINS, "arduino:avr:nano"),
    "esp32-devkitc-32e": Board("ESP32 Dev Module", "IO", {"VP": "36", "VN": "39", "TX": "1", "RX": "3"}),
    "raspberry-pi-pico": Board("Raspberry Pi Pico", "GP"),
}


class BoardPin(Model):
    pin: str = Field(description="Name in the circuit")
    in_code: str = Field(description="What to write in the code, such as 25 or A0")
    net: str
    connected_to: list[str] = Field(description="What it leads to, looking through resistors")
    input_only: bool


class BusWiring(Model):
    """A display, sensor or other module that Forge can imitate when the code runs."""

    ref: Ref
    name: str
    address: str | None = Field(description="On I2C, such as 0x3C")
    problem: str | None = Field(description="Why it can't answer the code, if the circuit already shows that")
    clock: bool = Field(description="It shows the time, which firmware_run can set")


class BoardCode(Model):
    ref: Ref
    name: str
    ide_name: str | None = Field(description="Board to choose in the Arduino IDE, if known")
    in_circuit: bool = Field(description="False for code whose board was removed")
    can_check: bool = Field(default=False, description="Whether firmware_check knows this board")
    pins: list[BoardPin] = Field(description="The connected pins that code can use")
    bus_parts: list[BusWiring] = Field(
        default_factory=list, description="Displays, sensors and other modules that answer the code"
    )
    path: RelPath
    code: str | None = Field(description="None if nothing was written yet")
    revision: str | None = Field(description="Changes with the code; firmware_set needs it")
    starter: str = Field(description="A sketch to begin with, made from the circuit")


class FirmwareGetIn(Model):
    ref: Ref | None = Field(default=None, description="Only this board, such as U1")


class FirmwareGetOut(Model):
    boards: list[BoardCode]


def code_path(store: ProjectStore, ref: str) -> Path:
    if not _SAFE.fullmatch(ref):
        raise ValidationFailed("code needs a board name of letters, digits, - and _", {"ref": ref})
    return store.resolve(_FOLDER, ref, f"{ref}.ino")


def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except UnicodeDecodeError as exc:
        raise ValidationFailed("the code file isn't UTF-8 text", {"path": path.name}) from exc


def _revision(code: str | None) -> str | None:
    return None if code is None else hashlib.sha256(code.encode()).hexdigest()[:16]


def sketches(store: ProjectStore) -> dict[str, Path]:
    """Every saved sketch, by board."""
    found = sorted(store.resolve(_FOLDER).glob("*/*.ino"))
    return {p.stem: p for p in found if p.stem == p.parent.name and _SAFE.fullmatch(p.stem)}


def _part(instance: ComponentInstance) -> Component | None:
    try:
        return get_part(instance.component_id)
    except NotFound:
        return None


def _label(instance: ComponentInstance) -> str:
    value = instance.value
    text = f"{value.value:g} {value.unit}" if isinstance(value, Quantity) else ""
    return f"{instance.ref} ({text})" if text else instance.ref


_SUPPLY = {"ground", "power_in", "power_out"}


def _kind(parts: dict[Ref, ComponentInstance], pin: PinRef) -> str:
    part = _part(parts[pin.ref]) if pin.ref in parts else None
    return next((p.kind for p in part.pins if p.id == pin.pin), "") if part else ""


def _pins(circuit: Circuit, ref: Ref, board: Component) -> tuple[list[BoardPin], dict[str, set[Ref]]]:
    """The usable connected pins, and the parts that each of them reaches."""
    parts = {c.ref: c for c in circuit.components}
    names = BOARDS.get(board.id)
    nets = {(p.ref, p.pin): n for n in circuit.nets for p in n.pins}
    ends: dict[Ref, set[str]] = {}
    for net in circuit.nets:
        for p in net.pins:
            ends.setdefault(p.ref, set()).add(net.name)
    by_name = {n.name: n for n in circuit.nets}
    supplies = {n.name for n in circuit.nets if any(_kind(parts, p) in _SUPPLY for p in n.pins)}
    out: list[BoardPin] = []
    reached: dict[str, set[Ref]] = {}
    for pin in board.pins:
        net = nets.get((ref, pin.id))
        code = names.in_code(pin.id) if names else None
        if net is None or code is None or len(net.pins) < 2:
            continue
        told: list[str] = []
        seen: set[Ref] = {ref}
        for other in dict.fromkeys(p.ref for p in net.pins):
            if other in seen or other not in parts:
                continue
            seen.add(other)
            text = _label(parts[other])
            if parts[other].component_id == "resistor-generic":
                beyond = [
                    p.ref
                    for name in sorted(ends[other] - {net.name} - supplies)
                    for p in by_name[name].pins
                    if p.ref not in seen
                ]
                seen.update(beyond)
                if beyond:
                    text += f", then {' and '.join(dict.fromkeys(beyond))}"
            told.append(text)
        reached[pin.id] = seen - {ref}
        out.append(
            BoardPin(
                pin=pin.id, in_code=code, net=net.name, connected_to=told, input_only=pin.kind == "input"
            )
        )
    return out, reached


_DRIVEN = {ComponentCategory.SEMICONDUCTOR, ComponentCategory.DRIVER, ComponentCategory.MOTOR}
_READ = {ComponentCategory.SENSOR, ComponentCategory.SWITCH}


def in_numbers(in_code: str) -> int:
    """9 for "9", and 14 for "A0"."""
    return 14 + int(in_code[1:]) if in_code.startswith("A") else int(in_code)


def _on_buses(circuit: Circuit, ref: Ref, board: Component) -> list[Attached]:
    """The parts that Forge can imitate, seen from this board."""
    known = BOARDS.get(board.id)
    if known is None or known.compiler_name is None:
        return []
    numbers = {p.id: in_numbers(name) for p in board.pins if (name := known.in_code(p.id))}
    return attached(circuit, ref, numbers)


def _starter(
    circuit: Circuit,
    ref: Ref,
    name: str,
    pins: list[BoardPin],
    reached: dict[str, set[Ref]],
    buses: list[Attached],
) -> str:
    parts = {c.ref: c for c in circuit.components}
    constants: list[str] = []
    setup: list[str] = []
    used: set[str] = set()
    on_i2c = [p for p in buses if p.address is not None and not p.problem]
    for p in on_i2c:
        base = re.sub(r"\W", "_", p.ref).upper()
        constants.append(f"const byte {base}_ADDRESS = 0x{p.address:02X};  // {p.device.title}, on I2C")
    if on_i2c:
        constants = ["#include <Wire.h>  // I2C: SDA is A4 and SCL is A5", "", *constants]
        setup.append("  Wire.begin();")
    roles = {(p.ref, number): role for p in buses for role, number in p.pins.items()}
    for p in pins:
        number = in_numbers(p.in_code) if buses else -1
        if on_i2c and number in (SDA, SCL):
            continue
        if role := next((role for (_, n), role in roles.items() if n == number), None):
            on = " and ".join(sorted({r for (r, n), _ in roles.items() if n == number}))
            name_of = f"{role.upper()}_PIN"
            if name_of in used:  # two of the same kind
                name_of = f"{re.sub(r'\W', '_', on).upper()}_{name_of}"
            used.add(name_of)
            read = next((role in b.device.heard for b in buses if b.pins.get(role) == number), False)
            own = next((b.device.chip == "keypad" for b in buses if b.pins.get(role) == number), False)
            mode = ("INPUT_PULLUP" if own or role == "sw" else "INPUT") if read else "OUTPUT"
            constants.append(f"const int {name_of} = {p.in_code};  // {on}")
            setup.append(f"  pinMode({name_of}, {mode});")
            continue
        known = {r: part.category for r in sorted(reached[p.pin]) if (part := _part(parts[r]))}
        driven = next((r for r, c in known.items() if c in _DRIVEN), None)
        read = next((r for r, c in known.items() if c in _READ), None)
        base = re.sub(r"\W", "_", driven or read or p.pin).upper()
        constant = f"{base}_PIN"
        if constant in used:  # a driver has several inputs
            constant = f"{base}_{re.sub(r'\W', '_', p.pin)}_PIN"
        used.add(constant)
        note = f"  // {'; '.join(p.connected_to)}" if p.connected_to else ""
        constants.append(f"const int {constant} = {p.in_code};{note}")
        if read and not driven or p.input_only:
            setup.append(f"  pinMode({constant}, INPUT);")
        elif driven and not read:
            setup.append(f"  pinMode({constant}, OUTPUT);")
        else:
            setup.append(f"  // pinMode({constant}, OUTPUT);  // or INPUT")
    head = f"// Code for {ref}, {name}.\n"
    head += (
        "// The pins are connected like this in the circuit:\n"
        if pins
        else "// None of its pins is connected yet.\n"
    )
    return "\n".join(
        [
            head + "\n".join(constants),
            "",
            "// Runs once, when the board starts.",
            "void setup() {",
            *setup,
            "}",
            "",
            "// Runs again and again.",
            "void loop() {",
            "}",
            "",
        ]
    )


def _boards(store: ProjectStore) -> list[tuple[Circuit, ComponentInstance, Component]]:
    """The microcontrollers of the user's draft, then those that only the design has."""
    out: dict[Ref, tuple[Circuit, ComponentInstance, Component]] = {}
    for circuit in (shown_circuit(store), store.load_circuit()):
        for c in circuit.components:
            part = _part(c)
            if part and part.category is ComponentCategory.MCU and c.ref not in out:
                out[c.ref] = (circuit, c, part)
    return list(out.values())


def _describe(
    store: ProjectStore, ref: Ref, found: tuple[Circuit, ComponentInstance, Component] | None
) -> BoardCode:
    path = code_path(store, ref)
    code = _read(path)
    out = BoardCode(
        ref=ref, name="", ide_name=None, in_circuit=False, pins=[], path=store.relative(path), code=code,
        revision=_revision(code), starter="",
    )  # fmt: skip
    if found is None:
        return out
    circuit, _, part = found
    pins, reached = _pins(circuit, ref, part)
    known, buses = BOARDS.get(part.id), _on_buses(circuit, ref, part)
    return out.model_copy(
        update={
            "name": part.name,
            "ide_name": known.ide_name if known else None,
            "in_circuit": True,
            "can_check": bool(known and known.compiler_name),
            "pins": pins,
            "starter": _starter(circuit, ref, part.name, pins, reached, buses),
            "bus_parts": [
                BusWiring(
                    ref=p.ref,
                    name=p.device.title,
                    address=f"0x{p.address:02X}" if p.address else None,
                    problem=p.problem,
                    clock=p.device.clock,
                )
                for p in buses
            ],  # fmt: skip
        }
    )


@tool(name="firmware_get", title="Read board code", read_only=True, destructive=False, recorded=False)
def firmware_get(ctx: ToolContext, inp: FirmwareGetIn) -> FirmwareGetOut:
    """Read the program of each microcontroller in the circuit, with its connected pins, what they lead to and
    how the code calls them. `starter` is a sketch to begin with. The user's circuit draft counts too. Check
    the code with firmware_check. Try it with firmware_run, and
    never say that it was tested if it wasn't."""
    store = ctx.project
    boards = {c.ref: (circuit, c, part) for circuit, c, part in _boards(store) if _SAFE.fullmatch(c.ref)}
    refs = [*boards, *(r for r in sketches(store) if r not in boards)]
    if inp.ref is not None:
        if inp.ref not in refs:
            raise NotFound(f"there is no microcontroller {inp.ref}", {"boards": refs})
        refs = [inp.ref]
    return FirmwareGetOut(boards=[_describe(store, r, boards.get(r)) for r in refs])


class FirmwareSetIn(Model):
    ref: Ref = Field(description="The board, such as U1")
    code: Annotated[str, Field(max_length=MAX_CODE)] = Field(
        description="The whole Arduino sketch. Without any text, the board's code is removed"
    )
    revision: str | None = Field(
        default=None, description="`revision` of the code this replaces, from firmware_get. None for new code"
    )


class FirmwareSetOut(Model):
    path: RelPath
    revision: str | None


@tool(
    name="firmware_set",
    title="Write board code",
    read_only=False,
    destructive=True,
    any_stage=True,  # code isn't part of what the gates approve
    recorded=False,  # the page saves while the user types
)
def firmware_set(ctx: ToolContext, inp: FirmwareSetIn) -> FirmwareSetOut:
    """Save the program of one microcontroller as an Arduino sketch. Read it with firmware_get first and keep
    what the user wrote: it is refused if the code has changed since then. Use the pins from firmware_get, and
    comment the code so that a beginner can follow it. Then use
    firmware_check and firmware_run."""
    store = ctx.project
    path = code_path(store, inp.ref)
    with store.lock("firmware"):
        old = _read(path)
        if _revision(old) != inp.revision:
            raise Conflict("the code has changed since it was read", {"revision": _revision(old)})
        if old is None and all(c.ref != inp.ref for _, c, _ in _boards(store)):
            raise NotFound(f"there is no microcontroller {inp.ref} in the circuit")
        code = inp.code if inp.code.strip() else None
        if code is None:
            path.unlink(missing_ok=True)
        else:
            write_text_atomic(path, code)
        revision = _revision(code)
        # The user's page knows what it saved, and saves often.
        if code != old and (ctx.actor != "user" or (old is None) != (code is None)):
            ctx.emit("firmware.changed", FirmwareChanged(ref=inp.ref, exists=code is not None))
    return FirmwareSetOut(path=store.relative(path), revision=revision)


@dataclass(frozen=True)
class SavedCode:
    text: str
    revision: str
    board: str
    """What arduino-cli calls the board."""
    pins: dict[str, str]
    """Every pin that code can use, as in the circuit and as in code."""


def code_for(store: ProjectStore, ref: Ref) -> SavedCode:
    """The code of a board that Forge can compile."""
    code = _read(code_path(store, ref))
    if code is None:
        raise NotFound(f"there is no code for {ref} yet")
    part = next((part for _, c, part in _boards(store) if c.ref == ref), None)
    if part is None:
        raise NotFound(f"{ref} isn't in the circuit, so its kind of board isn't known")
    board = BOARDS.get(part.id)
    if board is None or board.compiler_name is None:
        raise ValidationFailed(
            f"Forge can only check and run code for the Arduino Uno and Nano, not {part.name}"
        )
    pins = {p.id: name for p in part.pins if (name := board.in_code(p.id))}
    return SavedCode(code, _revision(code) or "", board.compiler_name, pins)


class FirmwareCheckIn(Model):
    ref: Ref = Field(description="The board, such as U1")


class FirmwareCheckOut(Model):
    check: CodeCheck
    revision: str = Field(description="Of the code that was checked")


@tool(name="firmware_check", title="Check code", read_only=True, destructive=False, long_running=True)
def firmware_check(ctx: ToolContext, inp: FirmwareCheckIn) -> FirmwareCheckOut:
    """Compile the saved program of one microcontroller, and return its mistakes with their lines and how
    much of the board's memory it needs. If a library is missing, `missing` has the command that installs
    it, for the user to type; Forge downloads nothing. Works for Arduino Uno and Nano, if arduino-cli is
    installed. Code that compiles can still do the wrong thing: firmware_run shows what it does."""
    code = code_for(ctx.project, inp.ref)
    check = compile_sketch(inp.ref, code.text, code.board, lambda: ctx.cancelled)
    return FirmwareCheckOut(check=check, revision=code.revision)
