"""KiCad schematic export (KiCad 9 format, R12) and the electrical rules check of kicad-cli.

Symbols are drawn here and stored in the project's own library, so nothing depends on KiCad's libraries. Nets
are drawn as labels at the pins: always correct, and easy to rearrange in KiCad.
"""

import json
import math
import os
import shutil
import subprocess
import tempfile
import uuid
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal

from forge_core.errors import SimFailed
from forge_core.schemas import Circuit, Component, ComponentInstance, Model, Pin
from forge_core.units import Quantity
from forge_parts import get_part
from pydantic import Field

from forge_electronics.layout import Symbol, arrange, outline, pin_positions, symbol

_MM = 2.54  # one layout grid unit
_STUB = 0.5
_LIBRARY = "Forge"
_VERSION = "20250114"
_PIN_TYPES = {"ground": "power_in"}  # KiCad has no ground type; the others have the same names
_PAPERS = {"A4": (297, 210), "A3": (420, 297), "A2": (594, 420), "A1": (841, 594), "A0": (1189, 841)}
_FONT = "(effects (font (size 1.27 1.27))"


class ErcViolation(Model):
    severity: Literal["error", "warning"]
    type: str
    description: str
    items: list[str] = Field(default_factory=list, description="Pins and symbols concerned")


class ErcReport(Model):
    ran: bool
    reason: str = Field(default="", description="Why it didn't run")
    violations: list[ErcViolation] = Field(default_factory=list)


def quoted(text: str) -> str:
    text = " ".join(text.split()).replace("\\", "\\\\").replace('"', '\\"')
    return f'"{text}"'


def _n(value: float) -> str:
    text = f"{value:.4f}".rstrip("0").rstrip(".")
    return "0" if text in ("-0", "") else text


def _xy(x: float, y: float) -> str:
    return f"{_n(x * _MM)} {_n(y * _MM)}"


def pad_numbers(pins: list[Pin]) -> dict[str, str]:
    """Pin numbers: footprint pads if every pin has its own, else pin ids."""
    pads = [p.footprint_pad for p in pins]
    if all(pads) and len(set(pads)) == len(pads):
        return {p.id: str(p.footprint_pad) for p in pins}
    return {p.id: p.id for p in pins}


# --- Symbols --------------------------------------------------------------------------------------


def _line(*points: tuple[float, float]) -> str:
    joined = " ".join(f"(xy {_xy(x, y)})" for x, y in points)
    return f"(polyline (pts {joined}) (stroke (width 0.2) (type default)) (fill (type none)))"


def _body(kind: str, s: Symbol) -> tuple[list[str], float]:
    """Graphics, and the distance from the centre to where the pins start. y points up here."""

    def box(w: float, h: float, fill: str) -> str:
        return (
            f"(rectangle (start {_xy(-w, h)}) (end {_xy(w, -h)}) (stroke (width 0.2) (type default))"
            f" (fill (type {fill})))"
        )

    if kind == "resistor":
        return [box(1, 0.4, "none")], 1
    if kind == "inductor":
        return [box(1, 0.3, "outline")], 1
    if kind == "capacitor":
        return [_line((-0.15, 0.6), (-0.15, -0.6)), _line((0.15, 0.6), (0.15, -0.6))], 0.15
    if kind in ("diode", "led"):
        shapes = [_line((-0.5, 0.5), (-0.5, -0.5), (0.5, 0), (-0.5, 0.5)), _line((0.5, 0.5), (0.5, -0.5))]
        if kind == "led":
            shapes.append(_line((0, 0.6), (0.4, 1), (0.2, 1), (0.4, 1), (0.4, 0.8)))
        return shapes, 0.5
    if kind == "switch":
        return [_line((-0.8, 0), (0.7, 0.6))], 0.8
    if kind in ("motor", "source"):
        circle = (
            f"(circle (center 0 0) (radius {_n(_MM)}) (stroke (width 0.2) (type default)) (fill (type none)))"
        )
        return [circle], 1
    return [box(s.width / 2, s.height / 2, "background")], s.width / 2


def _symbol_name(c: ComponentInstance) -> str:
    mirrored = c.position is not None and c.position.mirrored
    # The value can decide the symbol, so parts that are drawn differently need different names.
    return c.component_id + ("-mirrored" if mirrored else "")


def _library_symbol(c: ComponentInstance, part: Component, qualified: bool) -> str:
    s, name = symbol(c), _symbol_name(c)
    flip = -1 if name.endswith("-mirrored") else 1
    shapes, start = _body(s.kind, s)
    pads = pad_numbers(c.pins)
    pins = []
    for pin in c.pins:
        x, y = s.pins[pin.id]
        side = (1 if x > 0 else -1) * flip
        length = _n((abs(x) - start) * _MM)
        kind = _PIN_TYPES.get(pin.kind, pin.kind)
        pins.append(
            f"(pin {kind} line (at {_xy(abs(x) * side, -y)} {180 if side > 0 else 0}) (length {length})"
            f" (name {quoted(pin.id)} {_FONT})) (number {quoted(pads[pin.id])} {_FONT})))"
        )
    small = s.kind != "chip"
    hide = " (hide yes)" if small else ""
    full = f"{_LIBRARY}:{name}" if qualified else name
    return "\n".join(
        [
            f"(symbol {quoted(full)} (pin_numbers (hide yes))"
            f" (pin_names (offset 0.5){hide})"
            " (exclude_from_sim no) (in_bom yes) (on_board yes)",
            f'(property "Reference" {quoted(_prefix(c.ref))}'
            f" (at 0 {_n((s.height / 2 + 1) * _MM)} 0) {_FONT}))",
            f'(property "Value" {quoted(part.name)} (at 0 {_n(-(s.height / 2 + 1) * _MM)} 0) {_FONT}))',
            f'(property "Footprint" "" (at 0 0 0) {_FONT} (hide yes)))',
            f'(property "Datasheet" {quoted(part.datasheet_url or "")} (at 0 0 0) {_FONT} (hide yes)))',
            f'(property "Description" {quoted(part.description)} (at 0 0 0) {_FONT} (hide yes)))',
            f"(symbol {quoted(name + '_0_1')} {' '.join(shapes)})",
            f"(symbol {quoted(name + '_1_1')}",
            *pins,
            ") (embedded_fonts no))",
        ]
    )


def _flag_symbol(qualified: bool) -> str:
    name = f"{_LIBRARY}:PWR_FLAG" if qualified else "PWR_FLAG"
    return (
        f"(symbol {quoted(name)} (power) (pin_numbers (hide yes)) (pin_names (offset 0) (hide yes))"
        " (exclude_from_sim no) (in_bom no) (on_board yes)\n"
        f'(property "Reference" "#FLG" (at 0 2.54 0) {_FONT} (hide yes)))\n'
        f'(property "Value" "PWR_FLAG" (at 0 3.81 0) {_FONT}))\n'
        f'(property "Footprint" "" (at 0 0 0) {_FONT} (hide yes)))\n'
        f'(property "Datasheet" "" (at 0 0 0) {_FONT} (hide yes)))\n'
        f'(property "Description" "Tells ERC that this net is powered" (at 0 0 0) {_FONT} (hide yes)))\n'
        f'(symbol "PWR_FLAG_0_1" {_line((0, 0), (0, 0.5), (-0.4, 0.75), (0, 1), (0.4, 0.75), (0, 0.5))})\n'
        f'(symbol "PWR_FLAG_1_1" (pin power_out line (at 0 0 90) (length 0) (name "pwr" {_FONT}))'
        f' (number "1" {_FONT}))))\n(embedded_fonts no))'
    )


def _prefix(ref: str) -> str:
    return ref.rstrip("0123456789") or "U"


def part_fields(part: Component) -> dict[str, str]:
    """What KiCad should know about a part, the same in the schematic and on the board."""
    return {
        "Datasheet": part.datasheet_url or "",
        "Description": part.description,
        "Manufacturer": part.manufacturer or "",
        "MPN": part.mpn or "",
        "Forge part": part.id,
    }


def value_text(c: ComponentInstance, part: Component) -> str:
    value = c.value if c.value is not None else part.params.get("value")
    return str(value) if isinstance(value, Quantity | str | int | float) else part.name


# --- Schematic ------------------------------------------------------------------------------------


def stable_id(name: str, *key: str) -> str:
    """The same circuit always gives the same file, and the board can point at the schematic's symbols."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, "/".join(["forge-kicad", name, *key])))


class _Sheet:
    def __init__(self, circuit: Circuit, name: str, footprints: Mapping[str, str]) -> None:
        self.footprints = footprints
        self.circuit = circuit.model_copy(deep=True)
        arrange(self.circuit)
        for c in self.circuit.components:  # labels need more room than the web app's wires
            assert c.position is not None
            spread = {"x": round(c.position.x * 3.2) / 2, "y": round(c.position.y * 3) / 2}
            c.position = c.position.model_copy(update=spread)
        self.name = name
        self.root = self.id("sheet")
        self.items: list[str] = []
        self.symbols: dict[str, tuple[str, str]] = {}
        boxes = [outline(c) for c in self.circuit.components]
        # Whole units keep pins on KiCad's grid.
        self.dx = 8 - math.floor(min((b.x0 for b in boxes), default=0))
        self.dy = 8 - math.floor(min((b.y0 for b in boxes), default=0))
        self.right = max((b.x1 for b in boxes), default=0) + self.dx
        self.bottom = max((b.y1 for b in boxes), default=0) + self.dy

    def id(self, *key: str) -> str:
        return stable_id(self.name, *key)

    def draw(self) -> None:
        nets = {(p.ref, p.pin): n for n in self.circuit.nets for p in n.pins}
        for c in self.circuit.components:
            part = get_part(c.component_id)
            name = _symbol_name(c)
            self.symbols[name] = (_library_symbol(c, part, True), _library_symbol(c, part, False))
            self.place(c, part)
            ends = pin_positions(c)
            for pin in c.pins:
                x, y = ends[pin.id][0] + self.dx, ends[pin.id][1] + self.dy
                net = nets.get((c.ref, pin.id))
                if net is not None:
                    self.label(net.name, x, y, self.outward(c, pin.id), f"{c.ref}.{pin.id}")
                elif part.category == "mcu" or pin.kind not in ("input", "power_in", "ground"):
                    self.items.append(
                        f"(no_connect (at {_xy(x, y)}) (uuid {quoted(self.id('nc', c.ref, pin.id))}))"
                    )
        self.flags()

    @staticmethod
    def outward(c: ComponentInstance, pin: str) -> tuple[int, int]:
        """Direction from the body to the end of a pin, on screen."""
        assert c.position is not None
        side = 1 if symbol(c).pins[pin][0] > 0 else -1
        side = -side if c.position.mirrored else side
        cos, sin = {0: (1, 0), 90: (0, 1), 180: (-1, 0), 270: (0, -1)}[c.position.rotation]
        return side * cos, side * sin

    def label(self, net: str, x: float, y: float, out: tuple[int, int], key: str) -> None:
        end = x + out[0] * _STUB, y + out[1] * _STUB
        angle, side = {
            (1, 0): (0, "left"),
            (-1, 0): (180, "right"),
            (0, -1): (90, "left"),
            (0, 1): (270, "right"),
        }[out]
        self.items += [
            f"(wire (pts (xy {_xy(x, y)}) (xy {_xy(*end)})) (stroke (width 0) (type default))"
            f" (uuid {quoted(self.id('wire', key))}))",
            f"(label {quoted(net)} (at {_xy(*end)} {angle}) {_FONT} (justify {side} bottom))"
            f" (uuid {quoted(self.id('label', key))}))",
        ]

    def symbol_block(self, lib: str, ref: str, value: str, at: tuple[float, float, int], **more: str) -> str:
        x, y, angle = at
        hidden = " (hide yes)"
        beside = more.pop("beside", "")
        up = float(more.pop("up", "1"))
        pads = more.pop("pads", "1").split("\n")
        rx, ry = (x + 0.9, y - 0.4) if beside else (x, y - up - 1.2)
        vx, vy = (x + 0.9, y + 0.4) if beside else (x, y - up - 0.5)
        turn = angle if angle in (90, 270) else 0  # text turns with its symbol, so turn it back
        justify = " (justify right)" if beside else ""  # upside down, so right means left
        text = [
            f'(property "Reference" {quoted(ref)} (at {_xy(rx, ry)} {turn}) {_FONT}{justify}'
            f"{hidden if ref.startswith('#') else ''}))",
            f'(property "Value" {quoted(value)} (at {_xy(vx, vy)} {turn}) {_FONT}{justify}))',
        ]
        text += [
            f"(property {quoted(k.replace('_', ' '))} {quoted(v)} (at {_xy(x, y)} 0) {_FONT}{hidden}))"
            for k, v in more.items()
        ]
        pins = [f"(pin {quoted(p)} (uuid {quoted(self.id('pin', ref, p))}))" for p in pads]
        return "\n".join(
            [
                f"(symbol (lib_id {quoted(f'{_LIBRARY}:{lib}')}) (at {_xy(x, y)} {angle}) (unit 1)"
                " (exclude_from_sim no)"
                f" (in_bom {'no' if ref.startswith('#') else 'yes'}) (on_board yes) (dnp no)"
                f" (uuid {quoted(self.id('symbol', ref))})",
                *text,
                *pins,
                f"(instances (project {quoted(self.name)} (path {quoted('/' + self.root)}"
                f" (reference {quoted(ref)}) (unit 1)))))",
            ]
        )

    def place(self, c: ComponentInstance, part: Component) -> None:
        assert c.position is not None
        box = outline(c)
        # KiCad turns anticlockwise, the layout clockwise.
        at = c.position.x + self.dx, c.position.y + self.dy, (360 - c.position.rotation) % 360
        upright = symbol(c).kind != "chip" and c.position.rotation % 180 != 0
        self.items.append(
            self.symbol_block(
                _symbol_name(c),
                c.ref,
                value_text(c, part),
                at,
                beside="yes" if upright else "",
                up=str((box.y1 - box.y0) / 2),
                pads="\n".join(pad_numbers(c.pins).values()),
                Footprint=self.footprints.get(c.ref) or part.footprint or "",
                **part_fields(part),
            )
        )

    def flags(self) -> None:
        """KiCad wants a power output on every net that has power inputs, for example behind an inductor."""
        kinds = {(c.ref, p.id): p.kind for c in self.circuit.components for p in c.pins}
        x, y = 8.0, math.ceil(self.bottom) + 5
        number = 0
        for net in self.circuit.nets:
            found = {kinds[p.ref, p.pin] for p in net.pins}
            if "power_out" in found or not found & {"power_in", "ground"}:
                continue
            number += 1
            self.symbols["PWR_FLAG"] = (_flag_symbol(True), _flag_symbol(False))
            block = self.symbol_block(
                "PWR_FLAG", f"#FLG{number:02d}", "PWR_FLAG", (x, y, 0), Footprint="", Datasheet=""
            )
            self.items.append(block)
            self.label(net.name, x, y, (0, 1), f"flag.{net.name}")
            x += 6
        if number:
            self.right, self.bottom = max(self.right, x), y + 3

    def paper(self) -> str:
        width, height = (self.right + 8) * _MM, (self.bottom + 16) * _MM  # the title block is at the bottom
        for name, (w, h) in _PAPERS.items():
            if width <= w and height <= h:
                return quoted(name)
        return f'"User" {_n(width)} {_n(height)}'

    def text(self) -> str:
        self.draw()
        return "\n".join(
            [
                f'(kicad_sch (version {_VERSION}) (generator "forge") (generator_version "9.0")',
                f"(uuid {quoted(self.root)}) (paper {self.paper()})",
                f'(title_block (title {quoted(self.name)}) (comment 1 "Generated by Forge"))',
                "(lib_symbols",
                *(self.symbols[k][0] for k in sorted(self.symbols)),
                ")",
                *self.items,
                '(sheet_instances (path "/" (page "1")))',
                "(embedded_fonts no))",
                "",
            ]
        )

    def library(self) -> str:
        head = '(kicad_symbol_lib (version 20241209) (generator "forge") (generator_version "9.0")'
        return "\n".join([head, *(self.symbols[k][1] for k in sorted(self.symbols)), ")", ""])


def export_kicad(
    circuit: Circuit,
    folder: Path,
    name: str,
    footprints: Mapping[str, str] | None = None,
    settings: Mapping[str, Any] | None = None,
) -> list[Path]:
    """Write a KiCad project: schematic, project file and symbol library. The schematic comes first.
    `footprints` (by ref) and `settings` of the project file belong to a board."""
    folder.mkdir(parents=True, exist_ok=True)
    sheet = _Sheet(circuit, name, footprints or {})
    table = (
        f'(sym_lib_table (version 7) (lib (name "{_LIBRARY}") (type "KiCad")'
        f' (uri "${{KIPRJMOD}}/{_LIBRARY}.kicad_sym") (options "") (descr "Symbols drawn by Forge")))\n'
    )
    files = {
        f"{name}.kicad_sch": sheet.text(),
        f"{name}.kicad_pro": json.dumps(
            {"meta": {"filename": f"{name}.kicad_pro", "version": 3}, **(settings or {})}, indent=2
        )
        + "\n",
        f"{_LIBRARY}.kicad_sym": sheet.library(),
        "sym-lib-table": table,
    }
    for file, text in files.items():
        (folder / file).write_text(text)
    return [folder / file for file in files]


def kicad_cli(*args: str, timeout: float = 120) -> subprocess.CompletedProcess[str]:
    """Run kicad-cli with its own empty settings, so the user's aren't read or changed."""
    program = shutil.which("kicad-cli")
    if program is None:
        raise FileNotFoundError("kicad-cli")
    with tempfile.TemporaryDirectory(prefix="forge-kicad-") as home:
        env = {**os.environ, "HOME": home, "KICAD_CONFIG_HOME": home, "XDG_CACHE_HOME": home}
        return subprocess.run(
            [program, *args],
            capture_output=True,
            text=True,
            timeout=timeout,
            env=env,
            stdin=subprocess.DEVNULL,
        )


def run_erc(schematic: Path) -> ErcReport:
    """KiCad's electrical rules check. Without KiCad the report says that it didn't run.

    Raises SimFailed if KiCad can't load the schematic.
    """
    with tempfile.TemporaryDirectory(prefix="forge-erc-") as folder:
        report = Path(folder, "erc.json")
        try:
            done = kicad_cli(
                "sch", "erc", "--format", "json", "--severity-all", "-o", str(report), str(schematic)
            )
        except FileNotFoundError:
            return ErcReport(ran=False, reason="kicad-cli isn't installed")
        except subprocess.TimeoutExpired:
            return ErcReport(ran=False, reason="kicad-cli took too long")
        if done.returncode != 0 or not report.exists():
            raise SimFailed(
                "KiCad couldn't check the schematic", {"output": (done.stdout + done.stderr)[-2000:]}
            )
        data = json.loads(report.read_text())
    return ErcReport(
        ran=True,
        violations=[
            ErcViolation(
                severity="error" if v["severity"] == "error" else "warning",
                type=v["type"],
                description=v["description"],
                items=[i["description"] for i in v.get("items", [])],
            )
            for sheet in data["sheets"]
            for v in sheet["violations"]
        ],
    )
