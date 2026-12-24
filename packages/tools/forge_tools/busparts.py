"""What displays, sensors and other modules did while code ran: did they answer, and what was to be seen or
heard?"""

import base64
import json
import struct
import zlib
from collections.abc import Mapping
from pathlib import Path
from typing import Annotated, Any

import numpy as np
from forge_core.errors import NotFound, ValidationFailed
from forge_core.schemas import Circuit, ImageRef, Model, Ref, SimKind, SimRun
from forge_core.store import ProjectStore
from forge_core.units import Duration, Quantity
from forge_electronics.circuit import quantity
from forge_electronics.devices import DEVICES, SEEN, Attached, Look, Seen
from forge_electronics.simulation import Waveforms
from forge_parts import get_part
from forge_parts.own import base_of
from pydantic import Field, FiniteFloat

from forge_tools.registry import ToolContext, tool

SUPPLY_TOLERANCE = 0.05
_FILE = "displays.json"
_SCANNING = 8  # code that calls more addresses than this is looking for parts, not calling one


Shot = tuple[Ref, float, float, str, dict[str, Any]]
"""A picture as it comes from `buses.mjs`: part, time, brightness, `Picture.rows`, and `text` or `hertz`."""


class BusPart(Model):
    """A display, sensor or other module, and how the code got on with it."""

    ref: Ref
    name: str
    address: str | None = Field(description="On I2C, such as 0x3C")
    answered: bool
    message: str = Field(description="How it went. If it didn't answer: why, and what to change")


class Picture(Model):
    at: Duration
    light: FiniteFloat = Field(description="Brightness, 0 to 1. 0 is dark")
    rows: str = Field(
        description="Base64, by the display's `look`. dots: one bit per pixel, row by row, the left pixel "
        "first. pixels, ring, lamp: red, green and blue of each light. digits: a byte for each digit, with "
        "the segments A to G from the lowest bit on, and the dot"
    )
    text: str = Field(default="", description="The letters on a character display")
    hertz: FiniteFloat | None = Field(default=None, description="The tone of a buzzer")


class Display(Model):
    """What one display showed, or what a buzzer played."""

    ref: Ref
    name: str
    width: int
    height: int
    colour: str
    look: Look = Field(default="dots", description="How to draw it")
    pictures: list[Picture] = Field(description="Each one holds until the next. Dark before the first")


def volts_across(part: Attached, waves: Waveforms) -> Any:
    """The supply voltage of a part, at each moment."""
    assert part.supply is not None
    return waves.channels[f"V({part.supply[0]})"] - waves.channels[f"V({part.supply[1]})"]


def limits(part: Attached) -> tuple[float, float]:
    assert part.supply is not None
    return part.supply[2] * (1 - SUPPLY_TOLERANCE), part.supply[3] * (1 + SUPPLY_TOLERANCE)


def _hex(address: int) -> str:
    return f"0x{address:02X}"


def _calls(called: dict[int, int]) -> str:
    return _and([_hex(a) for a in sorted(called)])


def _why(
    part: Attached, said: dict[str, Any], report: dict[str, Any], waves: Waveforms, pins: dict[int, str]
) -> str:
    """Why a part without a mistake in its wires said nothing all the same."""
    if part.supply is None:
        return " ".join(said["remarks"]) or "Nobody used it."
    volts = volts_across(part, waves)
    low, high = limits(part)
    if not np.any((volts >= low) & (volts <= high)):
        most, need = float(np.max(volts)), f"needs {part.supply[2]:g} to {part.supply[3]:g} V"
        return f"It has no power: it gets {max(most, 0):.2g} V, but {need}." if most < low else (
            f"Its supply of {most:.2g} V is too high: it {need}. A real one can be damaged."
        )  # fmt: skip
    if part.device.lines:
        return " ".join(said["remarks"]) or "Nothing happened to it."
    if part.address is not None:
        called = {int(a): n for a, n in report["called"].items()}
        if part.address not in called:
            if 0 < len(called) <= _SCANNING:
                return f"The code calls {_calls(called)}, but this part has the address {_hex(part.address)}."
            return "The code never called it."
        if report["held_low"]:
            return "The circuit holds SDA or SCL low, so nothing on this bus can talk."
        return "It had no power when the code called it."
    if report["wrong_mode"]:
        return "The code uses the wrong SPI mode for it. It needs SPI_MODE0."
    return _misplaced(part, report, pins) or f"The code never sent it anything complete: {part.device.wants}."


def _misplaced(part: Attached, report: dict[str, Any], pins: dict[int, str]) -> str | None:
    """A part on other pins than those of the SPI hardware, which the code uses."""
    if part.pins and report["spi_bytes"] and (part.pins["clk"] != 13 or part.pins.get("din", 11) != 11):
        din = f" and its {part.device.din} at {pins[part.pins['din']]}" if "din" in part.pins else ""
        return (
            f"SPI.h sends its clock on D13 and its data on D11, but this part has its {part.device.clk} at "
            f"{pins[part.pins['clk']]}{din}. Move the wires, or use shiftOut."
        )
    return None


def _and(words: list[str]) -> str:
    return ", ".join(words[:-1]) + (" and " if len(words) > 1 else "") + words[-1]


def _worked(part: Attached, where: str) -> str:
    if part.device.look == "sound":
        return f"It played, {where}."
    works = part.device.lines or (part.device.on_spi and part.device.outputs)
    return f"It works, {where}." if works else f"It answered {where}."


def describe(
    parts: list[Attached], report: dict[str, Any], waves: Waveforms, pins: dict[int, str]
) -> list[BusPart]:
    """`pins` are the board's pins in the circuit, by their number in code."""
    by_ref = {p["ref"]: p for p in report["parts"]}
    out: list[BusPart] = []
    for part in parts:
        said = by_ref.get(part.ref)
        answered = bool(said and said["answers"])
        if part.problem or said is None:
            message = part.problem or "It can't answer."
        elif not answered:
            message = _why(part, said, report, waves, pins)
        else:
            where = f"at {_hex(part.address)}" if part.address is not None else "on SPI"
            if part.device.lines or (part.device.on_spi and part.device.outputs):
                where = "at " + _and(
                    [pins[n] for n in dict.fromkeys(part.pins.values())] or [str(part.after)]
                )
            misplaced = _misplaced(part, report, pins)
            missed = said["calls"] - said["answers"]
            twins = [
                p.ref for p in parts
                if p.ref != part.ref and p.address == part.address and part.address and not p.problem
            ]  # fmt: skip
            message = " ".join(
                [
                    _worked(part, where),
                    *([f"It missed {missed} of {said['calls']} calls."] if missed > 0 else []),
                    *(
                        [f"{' and '.join(twins)} has the same address, so they talk at once."]
                        if twins
                        else []
                    ),
                    *([misplaced] if misplaced else []),
                    *said["remarks"],
                ]
            )
        address = _hex(part.address) if part.address is not None else None
        name = part.device.title
        out.append(BusPart(ref=part.ref, name=name, address=address, answered=answered, message=message))
    return out


def strangers(circuit: Circuit, parts: list[Attached], report: dict[str, Any]) -> list[str]:
    """What the code calls but isn't there, and parts whose chip Forge can't imitate."""
    notes: list[str] = []
    for c in circuit.components:
        part = get_part(c.component_id)
        if base_of(part.id) not in DEVICES and any(p.id in ("SDA", "SDI", "DIN") for p in c.pins):
            notes.append(f"Forge can't imitate {c.ref} ({part.name}) yet, so it doesn't answer the code.")
    known = {p.address for p in parts}
    called = {int(a): n for a, n in report["called"].items() if int(a) not in known}
    # With another part whose address differs, its own message says it.
    if 0 < len(called) <= _SCANNING and all(a is None for a in known):
        notes.append(f"The code calls {_calls(called)} on I2C, but no part in the circuit has that address.")
    return notes


def _size(part: Attached) -> tuple[int, int] | None:
    if part.device.look in ("pixels", "ring"):
        return round(part.settings.get("pixels", 1)), 1
    return (1, 1) if part.device.look in ("lamp", "sound") else part.device.screen


def shown(parts: list[Attached], pictures: list[Shot], seconds: float) -> list[Display]:
    return [
        Display(
            ref=p.ref, name=p.device.title, width=size[0], height=size[1], colour=p.device.colour,
            look=p.device.look, pictures=_pictures(p.ref, pictures, seconds),
        )
        for p in parts
        if (size := _size(p))
    ]  # fmt: skip


def _pictures(ref: Ref, shots: list[Shot], seconds: float) -> list[Picture]:
    return [
        Picture(at=Quantity(value=round(t, 6), unit="s"), light=light, rows=rows, **more)
        for r, t, light, rows, more in shots
        if r == ref and t <= seconds
    ]


_LOOK_S = 0.02  # the eye sees the mean of faster changes


def _lights(circuit: Circuit) -> list[tuple[Ref, Seen, float]]:
    """The parts that show something by their current alone, and the tone of a buzzer."""
    found = [(c, get_part(c.component_id)) for c in circuit.components if c.component_id in SEEN]
    return [(c.ref, SEEN[part.id], quantity(c, part, "frequency", "Hz") or 0.0) for c, part in found]


def look_at(circuit: Circuit, means: Mapping[str, float], at: float) -> list[Shot]:
    """What these parts show with such currents."""
    out: list[Shot] = []
    for ref, part, tone in _lights(circuit):
        two_legs = len(part.pins) == 1
        share = [
            max(0.0, means.get(f"I({ref})" if two_legs else f"I({ref}.{pin})", 0.0)) / part.full_a
            for pin in part.pins
        ]
        if part.look == "sound":
            on = share[0] > 0.4
            out.append((ref, at, float(on), "", {"hertz": tone} if on else {}))
        elif part.look == "lamp":
            # The eye sees a tenth of the light as about a third as bright.
            seen_as = bytes(round(min(1.0, s) ** (1 / 2.2) * 31) * 8 for s in share)
            out.append((ref, at, float(any(seen_as)), base64.b64encode(seen_as).decode(), {}))
        else:
            most = max(share)
            lit = sum(1 << n for n, s in enumerate(share) if s > 0.02 and s > most / 8)
            light = max(1, round(min(1.0, most) * 8)) / 8 if lit else 0.0
            out.append((ref, at, light, base64.b64encode(bytes([lit])).decode() if lit else "", {}))
    return out


def seen(circuit: Circuit, waves: Waveforms | None, seconds: float) -> list[Display]:
    """What such parts showed in a run. Without waves, only that they are there."""
    lights = _lights(circuit)
    shots: list[Shot] = []
    if waves is not None and lights:
        edges = np.arange(0, seconds + _LOOK_S / 2, _LOOK_S)
        names = [
            n
            for n in waves.channels
            if n.startswith("I(") and n[2:-1].partition(".")[0] in {r for r, *_ in lights}
        ]
        steps = np.diff(waves.axis)
        sums = {}
        for n in names:
            v = waves.channels[n]
            area = np.concatenate(([0.0], np.cumsum(steps * (v[1:] + v[:-1]) / 2)))
            sums[n] = np.diff(np.interp(edges, waves.axis, area)) / _LOOK_S
        last: dict[Ref, tuple[Any, ...]] = {}
        for k, at in enumerate(edges[:-1]):
            for shot in look_at(circuit, {n: float(v[k]) for n, v in sums.items()}, float(at)):
                if shot[2:] != last.get(shot[0], (0.0, "", {})):
                    shots.append(shot)
                    last[shot[0]] = shot[2:]
    return [
        Display(ref=ref, name=part.title, width=1, height=1, colour=part.colour, look=part.look,
                pictures=_pictures(ref, shots, seconds))
        for ref, part, _ in lights
    ]  # fmt: skip


def to_file(displays: list[Display]) -> dict[str, str]:
    """For `keep_run`: the file beside the results of the run."""
    return {_FILE: json.dumps([d.model_dump(mode="json") for d in displays])} if displays else {}


def load_displays(store: ProjectStore, run: SimRun) -> list[Display]:
    """What `to_file` kept with this run."""
    if "displays" not in run.parameters:
        return []
    try:
        saved = json.loads(store.run_path(run.id, run.kind, _FILE).read_text())
        return [Display.model_validate(d) for d in saved]
    except (OSError, ValueError) as exc:
        raise NotFound(f"the pictures of run {run.id} are gone or can't be read") from exc


def _bytes(picture: Picture | None, count: int) -> bytes:
    data = base64.b64decode(picture.rows) if picture else b""
    return data.ljust(count, b"\0")


def _pixels(display: Display, picture: Picture | None) -> np.ndarray[Any, Any]:
    size = display.width * display.height // 8
    bits = np.unpackbits(np.frombuffer(_bytes(picture, size), np.uint8))
    return bits.reshape(display.height, display.width)


def picture_at(display: Display, at: float) -> Picture | None:
    return next((p for p in reversed(display.pictures) if p.at.m_as("s") <= at + 1e-9), None)


_LETTERS = {
    0x3F: "0", 0x06: "1", 0x5B: "2", 0x4F: "3", 0x66: "4", 0x6D: "5", 0x7D: "6", 0x07: "7", 0x7F: "8",
    0x6F: "9", 0x77: "A", 0x7C: "b", 0x39: "C", 0x5E: "d", 0x79: "E", 0x71: "F", 0x40: "-", 0x00: " ",
    0x63: "°", 0x76: "H", 0x38: "L", 0x73: "P", 0x08: "_",
}  # fmt: skip


def as_text(display: Display, picture: Picture | None) -> str:
    """Two rows of pixels in each line, or what fits other displays better: letters, colours or a tone."""
    if display.look == "sound":
        return f"{picture.hertz:g} Hz" if picture and picture.hertz else "silent"
    if display.look in ("pixels", "ring", "lamp"):
        data = _bytes(picture, 3 * display.width)
        return " ".join(f"#{data[3 * i : 3 * i + 3].hex().upper()}" for i in range(display.width))
    if display.look == "digits":
        digits = _bytes(picture, display.width) if picture and picture.light else bytes(display.width)
        # The highest bit of the second of four digits is the colon.
        colon = display.width == 4
        return "".join(
            _LETTERS.get(d & 127, "?")
            + ((":" if colon and n == 1 else "." if not colon else "") if d & 128 else "")
            for n, d in enumerate(digits)
        )
    if picture and picture.text:
        return picture.text
    pixels = _pixels(display, picture)
    return "\n".join(
        "".join(" ▀▄█"[a + 2 * b] for a, b in zip(top, bottom, strict=True)).rstrip()
        for top, bottom in zip(pixels[::2], pixels[1::2], strict=True)
    )


def _disc(size: int) -> np.ndarray[Any, Any]:
    at = np.arange(size) - (size - 1) / 2
    return np.hypot(*np.meshgrid(at, at)) < size * 0.42


# The segments A to G and the dot: x0, y0, x1, y1 on a field of 14 x 22.
_SEGMENTS = [(3, 1, 10, 3), (10, 2, 12, 10), (10, 12, 12, 20), (3, 19, 10, 21), (1, 12, 3, 20), (1, 2, 3, 10),
             (3, 10, 10, 12), (12, 19, 14, 21)]  # fmt: skip


def _picture(display: Display, picture: Picture | None) -> np.ndarray[Any, Any]:
    """Red, green and blue of each point."""
    if display.look in ("pixels", "ring", "lamp"):
        data = np.frombuffer(_bytes(picture, 3 * display.width), np.uint8).reshape(-1, 3)
        lamp = np.kron(np.ones((1, display.width)), _disc(32))[:, :, None]
        colours = np.repeat(np.maximum(data, 25), 32, axis=0)[None, :, :]
        rows = lamp * colours
        # A long strip in lines of 16.
        parts = [rows[:, i : i + 512] for i in range(0, rows.shape[1], 512)]
        width = max(p.shape[1] for p in parts)
        return np.concatenate([np.pad(p, ((0, 0), (0, width - p.shape[1]), (0, 0))) for p in parts])
    if display.look == "digits":
        out = np.zeros((22, 16 * display.width))
        digits = _bytes(picture, display.width)
        for n, d in enumerate(digits):
            for bit, (x0, y0, x1, y1) in enumerate(_SEGMENTS):
                out[y0:y1, 16 * n + x0 : 16 * n + x1] = (
                    255 if picture and picture.light and d >> bit & 1 else 40
                )
        return np.kron(out, np.ones((8, 8)))[:, :, None] * np.array([1, 0.2, 0.15])
    scale = max(1, 512 // display.width) if display.width > 32 else 24
    pixels = np.kron(_pixels(display, picture), np.ones((scale, scale), np.uint8)) * 235 + 20
    if display.width <= 32:  # lamps with gaps between them
        pixels[::scale] = pixels[:, ::scale] = 0
    return np.repeat(pixels[:, :, None], 3, axis=2)


def _png(display: Display, picture: Picture | None) -> bytes:
    pixels = _picture(display, picture)
    height, width, _ = pixels.shape
    rows = b"".join(b"\0" + row.tobytes() for row in np.clip(pixels, 0, 255).astype(np.uint8))

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    head = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", head)
        + chunk(b"IDAT", zlib.compress(rows))
        + chunk(b"IEND", b"")
    )


def images(store: ProjectStore, run_id: str, displays: list[Display], at: float) -> list[ImageRef]:
    """What each display shows at one moment, as a file in the folder of the run."""
    out: list[ImageRef] = []
    for n, d in enumerate(displays, 1):
        if d.look == "sound":
            continue
        path: Path = store.run_path(run_id, SimKind.SPICE_TRAN, f"display-{n}-at-{at * 1000:.0f}ms.png")
        path.write_bytes(_png(d, picture_at(d, at)))
        out.append(ImageRef(path=store.relative(path), caption=f"{d.ref}, the {d.name}, at {at:.3g} s"))
    return out


class DisplayIn(Model):
    run_id: Annotated[str, Field(min_length=1)] = Field(description="A run of firmware_run")
    at: Duration | None = Field(default=None, description="Which moment of the run; the end if left out")
    as_text: bool = Field(
        default=False,
        description="Also describe it with letters, for a model that sees no images: dots as "
        "blocks, colours as #RRGGBB, a buzzer as its tone",
    )
    frames: bool = Field(
        default=False, description="Return every picture of the run, which is a lot. For the app"
    )


class DisplayOut(Model):
    displays: list[Display] = Field(description="Only with `frames`")
    texts: dict[Ref, str] = Field(description="Only with `as_text`")
    images: list[ImageRef]


@tool(
    name="firmware_get_display", title="Look at a display", read_only=True, destructive=False, recorded=False
)
def firmware_get_display(ctx: ToolContext, inp: DisplayIn) -> DisplayOut:
    """See what the displays, coloured LEDs and buzzers of the circuit did at one moment of a code run.
    firmware_run already gives the last picture; use this for an earlier one, such as just after a button was
    pressed."""
    store = ctx.project
    run = store.load_run(inp.run_id)
    if "displays" not in run.parameters:
        raise NotFound(f"run {inp.run_id} shows no display")
    displays = load_displays(store, run)
    length = run.parameters["stop_time"]
    end = length.m_as("s") if isinstance(length, Quantity) else 0.0
    at = inp.at.m_as("s") if inp.at else end
    if not 0 <= at <= end:
        raise ValidationFailed(f"the run lasts from 0 to {end:g} s")
    return DisplayOut(
        displays=displays if inp.frames else [],
        texts={d.ref: as_text(d, picture_at(d, at)) for d in displays} if inp.as_text else {},
        images=[] if inp.frames else images(store, run.id, displays, at),
    )
