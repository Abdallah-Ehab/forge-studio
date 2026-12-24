"""The board as KiCad files: `.kicad_pcb` with its footprints, KiCad's design rules check, and the files that
a board maker needs. Net names get KiCad's "/" in front, because the schematic uses local labels."""

import json
import math
import re
import subprocess
import tempfile
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from forge_core.errors import SimFailed
from forge_core.schemas import ComponentInstance
from forge_parts import get_part
from forge_parts.footprints import Footprint

from forge_electronics.board import RULES, Board, BoardPart, net_needs, nets_of, placed_pads, shape_of, turned
from forge_electronics.kicad import (
    ErcReport,
    ErcViolation,
    kicad_cli,
    pad_numbers,
    part_fields,
    quoted,
    stable_id,
    value_text,
)

_VERSION = "20241229"  # KiCad 9
ORIGIN = 30.0  # mm, so that the board doesn't lie in the corner of the sheet
_LIBRARY = "Forge"
_LAYERS = (
    '(0 "F.Cu" signal) (2 "B.Cu" signal) (13 "F.Paste" user) (15 "B.Paste" user)'
    ' (5 "F.SilkS" user "F.Silkscreen") (7 "B.SilkS" user "B.Silkscreen") (1 "F.Mask" user) (3 "B.Mask" user)'
    ' (25 "Edge.Cuts" user)'
    ' (27 "Margin" user) (31 "F.CrtYd" user "F.Courtyard") (29 "B.CrtYd" user "B.Courtyard")'
    ' (35 "F.Fab" user) (33 "B.Fab" user)'
)
GERBER_LAYERS = "F.Cu,B.Cu,F.Mask,B.Mask,F.SilkS,B.SilkS,F.Paste,Edge.Cuts"


def _n(value: float) -> str:
    text = f"{value:.4f}".rstrip("0").rstrip(".")
    return "0" if text in ("", "-0", "-") else text


def _effects() -> str:
    """Letters 1 mm high with 0.15 mm lines, the smallest that board makers print well."""
    return "(effects (font (size 1 1) (thickness 0.15)))"


def _line(a: tuple[float, float], b: tuple[float, float], layer: str, width: float) -> str:
    return (
        f"(fp_line (start {_n(a[0])} {_n(a[1])}) (end {_n(b[0])} {_n(b[1])})"
        f' (stroke (width {_n(width)}) (type solid)) (layer "{layer}"))'
    )


def _loose(ref: str, pin: str, number: str) -> str:
    return f"unconnected-({ref}-Pad{number})" if pin == number else f"unconnected-({ref}-{pin}-Pad{number})"


def _clipped(a: tuple[float, float], b: tuple[float, float], shape: Footprint) -> Iterable[tuple[Any, Any]]:
    """The pieces of a printed line that don't run over a pad."""
    length = math.dist(a, b)
    count = max(1, math.ceil(length / 0.1))
    run: list[tuple[float, float]] = []
    for n in range(count + 1):
        x, y = a[0] + (b[0] - a[0]) * n / count, a[1] + (b[1] - a[1]) * n / count
        over = any(abs(x - p.x) < p.w / 2 + 0.25 and abs(y - p.y) < p.h / 2 + 0.25 for p in shape.pads)
        if not over:
            run.append((x, y))
        if (over or n == count) and run:
            if math.dist(run[0], run[-1]) > 0.15:
                yield run[0], run[-1]
            run = []


def _pad(
    shape: Footprint,
    n: int,
    numbers: dict[str, str],
    nets: dict[str, tuple[int, str]],
    turn: int,
    library: bool,
) -> str:
    pad = shape.pads[n]
    kind = "thru_hole" if pad.drill else "smd"
    form = "circle" if pad.shape == "circle" else "rect" if pad.drill else "roundrect"
    layers = '"*.Cu" "*.Mask"' if pad.drill else '"F.Cu" "F.Mask" "F.Paste"'
    # Of a pin that isn't connected, only the first pad is that pin: the others need no track to it.
    joined = nets.get(pad.pin or "", (0, ""))[1].startswith("/")
    again = not joined and any(p.pin == pad.pin for p in shape.pads[:n])
    number = numbers.get(pad.pin, pad.pin) if pad.pin and not again else f"NC{pad.number}"
    out = f"(pad {quoted(number)} {kind} {form} (at {_n(pad.x)} {_n(pad.y)} {turn})"
    out += f" (size {_n(pad.w)} {_n(pad.h)})"
    if pad.drill:
        out += f" (drill {_n(pad.drill)})"
    out += f" (layers {layers})"
    if form == "roundrect":
        out += " (roundrect_rratio 0.15)"
    if pad.pin in nets and not again and not library:
        number_, name = nets[pad.pin]
        out += f" (net {number_} {quoted(name)})"
    return out + ")"


def _footprint(
    shape: Footprint, name: str, ref: str, value: str, *, place: BoardPart | None = None, path: str = "",
    numbers: dict[str, str] | None = None, nets: dict[str, tuple[int, str]] | None = None,
    fields: dict[str, str] | None = None, library: bool = False,
) -> str:  # fmt: skip
    turn = place.rotation if place else 0
    x, y = shape.name_at
    angle = turn if turn in (0, 90) else turn - 180  # text turns with its footprint; keep it readable
    smd = all(not p.drill for p in shape.pads)
    where = f" (at {_n(place.x + ORIGIN)} {_n(place.y + ORIGIN)} {turn})" if place else ""
    out = [f"(footprint {quoted(f'{_LIBRARY}:{name}' if place else name)}"]
    if not place:
        out.append(f'(version {_VERSION}) (generator "forge")')
    out.append('(layer "F.Cu")' + where)
    out.append(f"(descr {quoted(shape.name)})")
    out.append(
        f'(property "Reference" {quoted(ref)} (at {_n(x)} {_n(y)} {angle}) (layer "F.SilkS") {_effects()})'
    )
    out.append(
        f'(property "Value" {quoted(value)} (at {_n(x)} {_n(y + 1.5)} {angle}) (layer "F.Fab") {_effects()})'
    )
    for key, text in (fields or {}).items():
        out.append(
            f'(property {quoted(key)} {quoted(text)} (at 0 0 0) (layer "F.Fab") (hide yes) {_effects()})'
        )
    if path:
        out.append(f"(path {quoted(path)})")
    out.append(f"(attr {'smd' if smd else 'through_hole'})")
    for points in shape.drawing:
        for a, b in zip(points, points[1:], strict=False):
            out.append(_line(a, b, "F.Fab", 0.1))
            out += [_line(p, q, "F.SilkS", 0.15) for p, q in _clipped(a, b, shape)]
    if shape.dot:
        dx, dy = shape.dot
        out.append(
            f"(fp_circle (center {_n(dx)} {_n(dy)}) (end {_n(dx + 0.12)} {_n(dy)})"
            ' (stroke (width 0.2) (type solid)) (fill none) (layer "F.SilkS"))'
        )
    for label in shape.labels:
        turned_text = (turn + (90 if label.upright else 0)) % 360
        turned_text -= 180 if turned_text in (180, 270) else 0
        out.append(
            f"(fp_text user {quoted(label.text)} (at {_n(label.x)} {_n(label.y)} {turned_text})"
            f' (layer "F.SilkS") {_effects()})'
        )
    for x0, y0, x1, y1 in shape.courtyards:
        out.append(
            f"(fp_rect (start {_n(x0)} {_n(y0)}) (end {_n(x1)} {_n(y1)}) (stroke (width 0.05) (type solid))"
            ' (fill none) (layer "F.CrtYd"))'
        )
    out += [_pad(shape, n, numbers or {}, nets or {}, turn, library) for n in range(len(shape.pads))]
    return "\n".join([*out, "(embedded_fonts no))"])


def _hole(diameter: float, number: int = 0, at: tuple[float, float] | None = None) -> str:
    d, r = _n(diameter), _n(diameter / 2 + 1.85)
    name, ref = f"hole_{d}", f"H{number}" if at else "REF**"
    head = (
        f'"{_LIBRARY}:{name}" (layer "F.Cu") (at {_n(at[0] + ORIGIN)} {_n(at[1] + ORIGIN)})'
        if at
        else (f'"{name}" (version {_VERSION}) (generator "forge") (layer "F.Cu")')
    )
    return (
        f"(footprint {head}"
        f' (property "Reference" "{ref}" (at 0 0 0) (layer "F.Fab") (hide yes) {_effects()})'
        f' (property "Value" "Mounting hole" (at 0 0 0) (layer "F.Fab") (hide yes) {_effects()})'
        " (attr board_only exclude_from_pos_files exclude_from_bom)"
        f" (fp_circle (center 0 0) (end {r} 0) (stroke (width 0.05) (type solid)) (fill none)"
        f' (layer "F.CrtYd")) (pad "" np_thru_hole circle (at 0 0) (size {d} {d}) (drill {d})'
        ' (layers "*.Cu" "*.Mask")) (embedded_fonts no))'
    )


def library_name(ref: str, shape: Footprint) -> str:
    """Every part has its own footprint, because the numbers of the pads depend on what is connected."""
    return f"{re.sub(r'[^A-Za-z0-9_-]', '_', ref)}_{shape.id}"


def footprint_names(board: Board) -> dict[str, str]:
    return {p.ref: f"{_LIBRARY}:{library_name(p.ref, shape_of(p))}" for p in board.parts}


def project_settings(board: Board) -> dict[str, Any]:
    rules = RULES[board.rules]
    return {
        "board": {
            "design_settings": {
                "rules": {
                    "min_clearance": rules.clearance,
                    "min_copper_edge_clearance": rules.edge,
                    "min_track_width": rules.track,
                    "min_via_diameter": rules.via,
                    "min_via_annular_width": rules.ring,
                    "min_through_hole_diameter": min(rules.via_drill, 0.3),
                    "min_hole_clearance": rules.clearance,
                    "min_hole_to_hole": rules.hole_gap,
                    "min_text_height": 0.8,
                    "min_text_thickness": 0.1,
                    "min_silk_clearance": 0.0,
                    "min_resolved_spokes": 1,  # ground pads also have their own tracks
                }
            }
        },
        "net_settings": {
            "classes": [
                {
                    "name": "Default",
                    "clearance": rules.clearance,
                    "track_width": rules.track,
                    "via_diameter": rules.via,
                    "via_drill": rules.via_drill,
                }
            ],
            "meta": {"version": 4},
        },
    }


def board_text(board: Board, name: str) -> str:
    rules = RULES[board.rules]
    parts = {c.ref: c for c in board.circuit.components}
    names = [n.name for n in board.circuit.nets if n.pins]
    number = {net: n for n, net in enumerate(names, 1)}
    connected = nets_of(board.circuit)
    # The schematic's name for the net of a pin that isn't connected. No net can be called that, for its
    # brackets.
    loose = {}
    for part in board.parts:
        ids = pad_numbers(parts[part.ref].pins)
        for pin in dict.fromkeys(p.pin for p in shape_of(part).pads):
            if pin and (part.ref, pin) not in connected:
                loose[part.ref, pin] = len(names) + len(loose) + 1, _loose(part.ref, pin, ids[pin])

    def net(of: str) -> str:
        return f"(net {number[of]})"

    out = [
        f'(kicad_pcb (version {_VERSION}) (generator "forge") (generator_version "9.0")',
        '(general (thickness 1.6) (legacy_teardrops no)) (paper "A3")',
        f'(title_block (title {quoted(name)}) (comment 1 "Generated by Forge. Check it first."))',
        f"(layers {_LAYERS})",
        "(setup (pad_to_mask_clearance 0.05) (allow_soldermask_bridges_in_footprints yes))",
        '(net 0 "")',
        *(f"(net {n} {quoted('/' + net_name)})" for net_name, n in number.items()),
        *(f"(net {n} {quoted(text)})" for n, text in loose.values()),
    ]
    for part in board.parts:
        c = parts[part.ref]
        shape = shape_of(part)
        numbers = pad_numbers(c.pins)
        nets = {pin: (number[n], "/" + n) for (ref, pin), n in connected.items() if ref == part.ref}
        nets |= {pin: entry for (ref, pin), entry in loose.items() if ref == part.ref}
        path = "/" + stable_id(name, "symbol", part.ref)
        data = get_part(c.component_id)
        out.append(
            _footprint(
                shape, library_name(part.ref, shape), part.ref, value_text(c, data),
                place=part, path=path, numbers=numbers, nets=nets, fields=part_fields(data),
            )
        )  # fmt: skip
    out += [_hole(hole.diameter, n, (hole.x, hole.y)) for n, hole in enumerate(board.holes, 1)]
    for t in board.tracks:
        layer = "F.Cu" if t.layer == "top" else "B.Cu"
        for a, b in zip(t.points, t.points[1:], strict=False):
            out.append(
                f"(segment (start {_n(a[0] + ORIGIN)} {_n(a[1] + ORIGIN)}) (end {_n(b[0] + ORIGIN)} "
                f"{_n(b[1] + ORIGIN)})"
                f' (width {_n(t.width)}) (layer "{layer}") {net(t.net)})'
            )
    for v in board.vias:
        out.append(
            f"(via (at {_n(v.x + ORIGIN)} {_n(v.y + ORIGIN)}) (size {_n(v.diameter)}) (drill {_n(v.drill)})"
            f' (layers "F.Cu" "B.Cu") {net(v.net)})'
        )
    corners = [(0, 0), (board.width, 0), (board.width, board.height), (0, board.height), (0, 0)]
    for a, b in zip(corners, corners[1:], strict=False):
        out.append(
            f"(gr_line (start {_n(a[0] + ORIGIN)} {_n(a[1] + ORIGIN)}) (end {_n(b[0] + ORIGIN)} "
            f"{_n(b[1] + ORIGIN)})"
            ' (stroke (width 0.1) (type solid)) (layer "Edge.Cuts"))'
        )
    ground = next((n.name for n in board.circuit.nets if n.kind == "ground" and n.pins), None)
    if board.ground_pour and ground:
        e = rules.edge
        inner = [(e, e), (board.width - e, e), (board.width - e, board.height - e), (e, board.height - e)]
        points = " ".join(f"(xy {_n(x + ORIGIN)} {_n(y + ORIGIN)})" for x, y in inner)
        gap, thin = max(0.3, rules.clearance), max(0.3, rules.track * 0.8)
        for layer in ("F.Cu", "B.Cu"):
            out.append(
                f'(zone {net(ground)} (net_name {quoted("/" + ground)}) (layer "{layer}")'
                f' (name "Ground {layer[0]}")'
                f" (hatch edge 0.5) (connect_pads (clearance {_n(gap)})) (min_thickness {_n(thin)})"
                f" (fill yes (thermal_gap {_n(gap)}) (thermal_bridge_width {_n(thin + 0.1)})"
                f" (island_removal_mode 0)) (polygon (pts {points})))"
            )
    return "\n".join([*out, "(embedded_fonts no))", ""])


def write_board(board: Board, folder: Path, name: str) -> list[Path]:
    """The `.kicad_pcb` and the footprint library, next to the schematic. The board comes first."""
    parts: dict[str, ComponentInstance] = {c.ref: c for c in board.circuit.components}
    connected = nets_of(board.circuit)
    target = folder / f"{name}.kicad_pcb"
    target.write_text(board_text(board, name))
    library = folder / f"{_LIBRARY}.pretty"
    library.mkdir(exist_ok=True)
    for old in library.glob("*.kicad_mod"):
        old.unlink()
    files = [target]
    for part in board.parts:
        shape = shape_of(part)
        file = library / f"{library_name(part.ref, shape)}.kicad_mod"
        if file not in files:
            numbers = pad_numbers(parts[part.ref].pins)
            nets = {pin: (0, "/") for (ref, pin) in connected if ref == part.ref}
            text = _footprint(
                shape,
                file.stem,
                "REF**",
                get_part(part.component_id).name,
                numbers=numbers,
                nets=nets,
                library=True,
            )
            file.write_text(text + "\n")
            files.append(file)
    for d in {hole.diameter for hole in board.holes}:
        file = library / f"hole_{_n(d)}.kicad_mod"
        file.write_text(_hole(d) + "\n")
        files.append(file)
    table = folder / "fp-lib-table"
    table.write_text(
        f'(fp_lib_table (version 7) (lib (name "{_LIBRARY}") (type "KiCad")'
        f' (uri "${{KIPRJMOD}}/{_LIBRARY}.pretty") (options "") (descr "Footprints made by Forge")))\n'
    )
    return [*files, table]


# --- KiCad's own programs -------------------------------------------------------------------------


def _kicad(*args: str) -> subprocess.CompletedProcess[str] | str:
    """The finished program, or why there is none."""
    try:
        return kicad_cli(*args)
    except FileNotFoundError:
        return "kicad-cli isn't installed"
    except subprocess.TimeoutExpired:
        return "kicad-cli took too long"


def run_drc(pcb: Path) -> ErcReport:
    """KiCad's design rules check, with a comparison with the schematic. It fills the ground areas and saves
    them in the file. Without KiCad the report says that it didn't run."""
    with tempfile.TemporaryDirectory(prefix="forge-drc-") as folder:
        report = Path(folder, "drc.json")
        done = _kicad(
            "pcb", "drc", "--format", "json", "--severity-all", "--schematic-parity", "--refill-zones",
            "--save-board", "-o", str(report), str(pcb),
        )  # fmt: skip
        if isinstance(done, str):
            return ErcReport(ran=False, reason=done)
        if done.returncode != 0 or not report.exists():
            raise SimFailed("KiCad couldn't check the board", {"output": (done.stdout + done.stderr)[-2000:]})
        data = json.loads(report.read_text())
    rows = [
        *data.get("violations", []),
        *data.get("unconnected_items", []),
        *data.get("schematic_parity", []),
    ]
    return ErcReport(
        ran=True,
        violations=[
            ErcViolation(
                severity="error" if v["severity"] == "error" else "warning",
                type=v["type"],
                description=v["description"],
                items=[i["description"] for i in v.get("items", [])],
            )
            for v in rows
        ],
    )


def make_gerbers(pcb: Path, folder: Path, check: Callable[[], None] = lambda: None) -> str:
    """Gerber and drill files for a board maker. Returns why there are none, or nothing."""
    for args in (
        ("gerbers", "--layers", GERBER_LAYERS, "--subtract-soldermask"),
        ("drill", "--excellon-separate-th", "--generate-map", "--map-format", "gerberx2"),
    ):
        check()
        done = _kicad("pcb", "export", args[0], *args[1:], "-o", f"{folder}/", str(pcb))
        if isinstance(done, str):
            return done
        if done.returncode != 0:
            raise SimFailed("KiCad couldn't write the files", {"output": (done.stdout + done.stderr)[-2000:]})
    return ""


# --- Printing at 1:1 ------------------------------------------------------------------------------


def print_svg(board: Board, side: str) -> str:
    """One side at its real size: the copper in black with white holes, or the places of the parts. The top
    copper is mirrored, because printed toner ends up the other way round on the board."""
    w, h = board.width + 10, board.height + 16
    out = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{_n(w)}mm" height="{_n(h)}mm"'
        f' viewBox="-5 -5 {_n(w)} {_n(h)}"'
        ' font-family="sans-serif">',
        f'<rect x="-5" y="-5" width="{_n(w)}" height="{_n(h)}" fill="white"/>',
    ]
    mirrored = side == "top"
    if mirrored:
        out.append(f'<g transform="translate({_n(board.width)} 0) scale(-1 1)">')
    out.append(
        f'<rect width="{_n(board.width)}" height="{_n(board.height)}" fill="none" stroke="black"'
        ' stroke-width="0.1"/>'
    )
    pads = placed_pads(board)
    if side == "parts":
        for part in board.parts:
            shape = shape_of(part)
            for points in shape.drawing:
                at = [turned(x, y, part.rotation) for x, y in points]
                text = " ".join(f"{_n(x + part.x)},{_n(y + part.y)}" for x, y in at)
                out.append(f'<polyline points="{text}" fill="none" stroke="black" stroke-width="0.15"/>')
            out.append(_svg_text(part.x, part.y + 0.5, part.ref, 1.6))
            for label in shape.labels:
                x, y = turned(label.x, label.y, part.rotation)
                out.append(_svg_text(part.x + x, part.y + y + 0.4, label.text, 1.0))
    else:
        for t in board.tracks:
            if t.layer == side:
                text = " ".join(f"{_n(x)},{_n(y)}" for x, y in t.points)
                out.append(
                    f'<polyline points="{text}" fill="none" stroke="black" stroke-width="{_n(t.width)}"'
                    ' stroke-linecap="round" stroke-linejoin="round"/>'
                )
    for p in pads:
        if side == "parts":
            out.append(f'<circle cx="{_n(p.x)}" cy="{_n(p.y)}" r="0.3" fill="black"/>')
        elif p.drill or side == "top":
            if p.round:
                out.append(f'<circle cx="{_n(p.x)}" cy="{_n(p.y)}" r="{_n(p.w / 2)}" fill="black"/>')
            else:
                out.append(
                    f'<rect x="{_n(p.x - p.w / 2)}" y="{_n(p.y - p.h / 2)}"'
                    f' width="{_n(p.w)}" height="{_n(p.h)}" fill="black"/>'
                )
    if side != "parts":
        out += [
            f'<circle cx="{_n(v.x)}" cy="{_n(v.y)}" r="{_n(v.diameter / 2)}" fill="black"/>'
            for v in board.vias
        ]
        # A small hole in the middle guides the drill.
        out += [f'<circle cx="{_n(p.x)}" cy="{_n(p.y)}" r="0.25" fill="white"/>' for p in pads if p.drill]
        out += [f'<circle cx="{_n(v.x)}" cy="{_n(v.y)}" r="0.2" fill="white"/>' for v in board.vias]
    for hole in board.holes:
        out.append(
            f'<circle cx="{_n(hole.x)}" cy="{_n(hole.y)}" r="{_n(hole.diameter / 2)}" fill="none"'
            ' stroke="black" stroke-width="0.15"/>'
        )
    if mirrored:
        out.append("</g>")
    y = board.height + 4
    out.append(
        f'<path d="M0 {_n(y)}h50M0 {_n(y - 1)}v2M50 {_n(y - 1)}v2" stroke="black"'
        ' stroke-width="0.2" fill="none"/>'
    )
    note = {
        "top": "top copper, mirrored",
        "bottom": "bottom copper, seen through the board",
        "parts": "parts, from above",
    }
    out.append(_svg_text(0, y + 4, f"{note[side]}. This line is 50 mm when printed at 100 %.", 2.2, "start"))
    return "\n".join([*out, "</svg>", ""])


def _svg_text(x: float, y: float, text: str, size: float, anchor: str = "middle") -> str:
    safe = text.replace("&", "&amp;").replace("<", "&lt;")
    return f'<text x="{_n(x)}" y="{_n(y)}" font-size="{_n(size)}" text-anchor="{anchor}">{safe}</text>'


def width_table(board: Board) -> list[tuple[str, float | None, str, float]]:
    return [(n.net, n.amps, n.why, n.width) for n in net_needs(board).values()]
