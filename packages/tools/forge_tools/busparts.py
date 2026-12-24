"""What displays and sensors on I2C and SPI did while code ran: did they answer, and what was to be seen?"""

import base64
import json
import struct
import zlib
from pathlib import Path
from typing import Annotated, Any

import numpy as np
from forge_core.errors import NotFound, ValidationFailed
from forge_core.schemas import Circuit, ImageRef, Model, Ref, SimKind
from forge_core.store import ProjectStore
from forge_core.units import Duration, Quantity
from forge_electronics.devices import DEVICES, Attached
from forge_electronics.simulation import Waveforms
from forge_parts import get_part
from forge_parts.own import base_of
from pydantic import Field, FiniteFloat

from forge_tools.registry import ToolContext, tool

SUPPLY_TOLERANCE = 0.05
_FILE = "displays.json"
_SCANNING = 8  # code that calls more addresses than this is looking for parts, not calling one


class BusPart(Model):
    """A part on I2C or SPI, and how the code got on with it."""

    ref: Ref
    name: str
    address: str | None = Field(description="On I2C, such as 0x3C")
    answered: bool
    message: str = Field(description="How it went. If it didn't answer: why, and what to change")


class Picture(Model):
    at: Duration
    light: FiniteFloat = Field(description="Brightness, 0 to 1. 0 is dark")
    rows: str = Field(description="Base64: one bit per pixel, row by row, the left pixel first")


class Display(Model):
    """What one display showed."""

    ref: Ref
    name: str
    width: int
    height: int
    colour: str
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
    words = [_hex(a) for a in sorted(called)]
    return ", ".join(words[:-1]) + (" and " if len(words) > 1 else "") + words[-1]


def _why(
    part: Attached, said: dict[str, Any], report: dict[str, Any], waves: Waveforms, pins: dict[int, str]
) -> str:
    """Why a part without a mistake in its wires said nothing all the same."""
    volts = volts_across(part, waves)
    low, high = limits(part)
    assert part.supply is not None
    if not np.any((volts >= low) & (volts <= high)):
        most, need = float(np.max(volts)), f"needs {part.supply[2]:g} to {part.supply[3]:g} V"
        return f"It has no power: it gets {max(most, 0):.2g} V, but {need}." if most < low else (
            f"Its supply of {most:.2g} V is too high: it {need}. A real one can be damaged."
        )  # fmt: skip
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
    return (
        _misplaced(part, report, pins)
        or "The code never sent it anything complete: 16 bits, and then CS from low to high."
    )


def _misplaced(part: Attached, report: dict[str, Any], pins: dict[int, str]) -> str | None:
    """A part on other pins than those of the SPI hardware, which the code uses."""
    if part.pins and report["spi_bytes"] and (part.pins["clk"] != 13 or part.pins.get("din", 11) != 11):
        din = f" and its {part.device.din} at {pins[part.pins['din']]}" if "din" in part.pins else ""
        return (
            f"SPI.h sends its clock on D13 and its data on D11, but this part has its {part.device.clk} at "
            f"{pins[part.pins['clk']]}{din}. Move the wires, or use shiftOut."
        )
    return None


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
            misplaced = _misplaced(part, report, pins)
            missed = said["calls"] - said["answers"]
            twins = [
                p.ref for p in parts
                if p.ref != part.ref and p.address == part.address and part.address and not p.problem
            ]  # fmt: skip
            message = " ".join(
                [
                    f"It answered {where}.",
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


def shown(
    parts: list[Attached], pictures: list[tuple[Ref, float, float, str]], seconds: float
) -> list[Display]:
    out: list[Display] = []
    for p in parts:
        if p.device.screen is None:
            continue
        mine = [
            Picture(at=Quantity(value=round(t, 6), unit="s"), light=light, rows=rows)
            for ref, t, light, rows in pictures
            if ref == p.ref and t <= seconds
        ]
        width, height = p.device.screen
        out.append(
            Display(
                ref=p.ref,
                name=p.device.title,
                width=width,
                height=height,
                colour=p.device.colour,
                pictures=mine,
            )
        )
    return out


def to_file(displays: list[Display]) -> dict[str, str]:
    """For `keep_run`: the file beside the results of the run."""
    return {_FILE: json.dumps([d.model_dump(mode="json") for d in displays])} if displays else {}


def _pixels(display: Display, picture: Picture | None) -> np.ndarray[Any, Any]:
    if picture is None or not picture.rows:
        return np.zeros((display.height, display.width), np.uint8)
    bits = np.unpackbits(np.frombuffer(base64.b64decode(picture.rows), np.uint8))
    return bits.reshape(display.height, display.width)


def picture_at(display: Display, at: float) -> Picture | None:
    return next((p for p in reversed(display.pictures) if p.at.m_as("s") <= at + 1e-9), None)


def as_text(display: Display, picture: Picture | None) -> str:
    """Two rows of pixels in each line."""
    pixels = _pixels(display, picture)
    return "\n".join(
        "".join(" ▀▄█"[a + 2 * b] for a, b in zip(top, bottom, strict=True)).rstrip()
        for top, bottom in zip(pixels[::2], pixels[1::2], strict=True)
    )


def _png(display: Display, picture: Picture | None) -> bytes:
    scale = max(1, 512 // display.width) if display.width > 32 else 24
    pixels = np.kron(_pixels(display, picture), np.ones((scale, scale), np.uint8)) * 235 + 20
    if display.width <= 32:  # lamps with gaps between them
        pixels[::scale] = pixels[:, ::scale] = 0
    height, width = pixels.shape
    rows = b"".join(b"\0" + row.tobytes() for row in pixels.astype(np.uint8))

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    head = struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0)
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
        path: Path = store.run_path(run_id, SimKind.SPICE_TRAN, f"display-{n}-at-{at * 1000:.0f}ms.png")
        path.write_bytes(_png(d, picture_at(d, at)))
        out.append(ImageRef(path=store.relative(path), caption=f"{d.ref}, the {d.name}, at {at:.3g} s"))
    return out


class DisplayIn(Model):
    run_id: Annotated[str, Field(min_length=1)] = Field(description="A run of firmware_run")
    at: Duration | None = Field(default=None, description="Which moment of the run; the end if left out")
    as_text: bool = Field(
        default=False, description="Also draw it with letters, for a model that sees no images"
    )
    frames: bool = Field(
        default=False, description="Return every picture of the run, which is a lot. For the app"
    )


class DisplayOut(Model):
    displays: list[Display] = Field(description="Only with `frames`")
    texts: dict[Ref, str] = Field(description="Only with `as_text`: two rows of pixels in each line")
    images: list[ImageRef]


@tool(
    name="firmware_get_display", title="Look at a display", read_only=True, destructive=False, recorded=False
)
def firmware_get_display(ctx: ToolContext, inp: DisplayIn) -> DisplayOut:
    """See what the displays of the circuit showed at one moment of a code run. firmware_run already gives the
    last picture; use this for an earlier one, such as just after a button was pressed."""
    store = ctx.project
    run = store.load_run(inp.run_id)
    if "displays" not in run.parameters:
        raise NotFound(f"run {inp.run_id} shows no display")
    path = store.run_path(run.id, run.kind, _FILE)
    try:
        displays = [Display.model_validate(d) for d in json.loads(path.read_text())]
    except (OSError, ValueError) as exc:
        raise NotFound(f"the pictures of run {inp.run_id} are gone or can't be read") from exc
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
