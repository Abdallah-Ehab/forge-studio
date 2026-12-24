"""Footprints: the pads and outlines of library parts on a circuit board, built from `footprints.yaml`.

Coordinates are plain numbers in mm, seen from above, with x to the right and y down. A footprint's origin is
near its middle, and pad 1 always lies on a whole multiple of `GRID` from it.
"""

import functools
import math
import re
from pathlib import Path
from typing import Any, Literal

import yaml
from forge_core.schemas import Component, Model
from pydantic import Field

from forge_parts.library import _Loader, get_part
from forge_parts.own import MODULE, base_of

GRID = 0.635  # mm
CHAR = 0.95  # mm, width of a letter in a 1 mm high label
_DATA = Path(__file__).parent / "footprints.yaml"
_WIRES = re.compile(r"(terminal|header)-(\d+)")

Box = tuple[float, float, float, float]


class Pad(Model):
    number: str = Field(description="As on the drawing of the part or module")
    pin: str | None = Field(description="Pin of the library part, or null if it has none for this pad")
    x: float
    y: float
    w: float
    h: float
    shape: Literal["circle", "rect"]
    drill: float = Field(description="Diameter of the hole; 0 for a pad on the surface")


class Label(Model):
    x: float
    y: float
    text: str
    upright: bool = Field(default=False, description="Turned by 90 degrees")


class Footprint(Model):
    id: str
    name: str
    pads: list[Pad]
    body: Box = Field(description="Size of the part: x0, y0, x1, y1")
    drawing: list[list[tuple[float, float]]] = Field(description="Its outline, as lines from point to point")
    dot: tuple[float, float] | None = Field(default=None, description="A mark next to pad 1")
    name_at: tuple[float, float] = Field(description="Middle of the printed name, such as R12")
    courtyards: list[Box] = Field(description="Room that no other part may enter")
    keep_clear: list[Box] = Field(
        default_factory=list, description="More room without other parts; it may lie outside the board"
    )
    labels: list[Label] = Field(default_factory=list, description="Printed next to the pads")
    leaves_board: bool = Field(description="Wires or a plug come here, so it belongs at the edge")
    for_wires: bool = Field(description="A place for the wires of a part that isn't on the board")
    sources: list[str]
    notes: list[str] = Field(default_factory=list)
    verified: bool = Field(description="The dimensions and the pin order come from sources that were read")


class RowModule(Model):
    """A small board with one row of pins that pushes into a breadboard."""

    pins: list[str] = Field(description="From left to right, seen from above with the row at `pins_at`")
    size: tuple[float, float] = Field(description="Width along the row and depth, in mm")
    pins_at: Literal["top", "bottom"]
    stands: bool = Field(default=False, description="Upright on its pins, with its front away from `pins_at`")
    behind: float = Field(default=2.54, description="How far it reaches past its pins at `pins_at`, in mm")
    sources: list[str]
    note: str = ""


@functools.cache
def _data() -> dict[str, Any]:
    return yaml.load(_DATA.read_text(), Loader=_Loader)  # noqa: S506 - _Loader is a SafeLoader


def _entry(part_id: str) -> dict[str, Any] | None:
    if part_id.startswith(MODULE):
        return {"use": ["header", "terminal"], "wires": [p.id for p in get_part(part_id).pins]}
    return _data()["parts"].get(base_of(part_id))


def known_parts() -> list[str]:
    return list(_data()["parts"])


def row_module(part_id: str) -> RowModule | None:
    """How a small board with one row of pins sits on a breadboard, or None if the part isn't one."""
    found = _data()["breadboard"]["modules"].get(part_id)
    return RowModule(pins=[str(p) for p in _data()["parts"][part_id]["wires"]], **found) if found else None


def beside_breadboard(part_id: str) -> str | None:
    """Why a part stays next to a breadboard although its pins would fit, or None."""
    return _data()["breadboard"]["beside"].get(part_id)


def footprint_choices(part_id: str) -> list[str]:
    """Ids of the footprints that fit a part, best for beginners first. Empty if Forge knows none."""
    entry = _entry(part_id)
    if entry is None:
        return []
    count = len(entry.get("wires") or get_part(part_id).pins)
    return [
        f"{u}-{count}" if u in ("terminal", "header") else u for u in entry.get("use", ["terminal", "header"])
    ]


def wire_choices(part: Component) -> list[str]:
    """What any part can get instead of its own footprint: a place for one wire per pin."""
    return [f"terminal-{len(part.pins)}", f"header-{len(part.pins)}"] if len(part.pins) <= 12 else []


def _raw_pads(shape: dict[str, Any]) -> list[tuple[str, float, float, float, float]]:
    w, h = shape.get("pad", (0, 0))
    if row := shape.get("row"):
        count, pitch, axis = row
        return [
            (str(n + 1), n * pitch if axis == "x" else 0, 0 if axis == "x" else n * pitch, w, h)
            for n in range(count)
        ]
    if dual := shape.get("dual"):
        side, pitch, width = dual
        left = [(str(n + 1), 0.0, n * pitch, w, h) for n in range(side)]
        return left + [(str(side + n + 1), width, (side - 1 - n) * pitch, w, h) for n in range(side)]
    pads = []
    for text in shape["pads"]:
        number, *rest = str(text).split()
        x, y, *size = (float(v) for v in rest)
        pads.append((number, x, y, *(size or (w, h))))
    return pads


def _wire_shape(kind: str, count: int) -> dict[str, Any]:
    shape = dict(_data()["packages"][kind])
    pitch = shape["wires"]
    more = (count - 1) * pitch
    for key in ("body", "courtyard"):
        x0, y0, x1, y1 = shape[key]
        shape[key] = [x0, y0, x1 + more, y1]
    return shape | {"row": [count, pitch, "x"], "name": f"{shape['name']}, {count}-way"}


def _pins(part: Component, entry: dict[str, Any], wires: bool) -> dict[str, str | None]:
    if wires:
        return {str(n + 1): pin for n, pin in enumerate(entry.get("wires") or [p.id for p in part.pins])}
    if entry["pins"] == "number":
        return {str(p.footprint_pad): p.id for p in part.pins}
    return {str(number): None if pin is None else str(pin) for number, pin in entry["pins"].items()}


def _side_label(number: str, text: str, pads: list[Pad], body: Box, dual: bool) -> Label:
    """A label for one pad: towards the middle of a module, else outside the part next to pad 1."""
    pad = next(p for p in pads if p.number == number)
    half = len(text) * CHAR / 2
    if dual:
        side = 1 if pad.x < (body[0] + body[2]) / 2 else -1
        return Label(x=pad.x + side * (pad.w / 2 + 0.5 + half), y=pad.y, text=text)
    return Label(x=min(body[0], pad.x - pad.w / 2) - 0.4 - half, y=pad.y, text=text)


def _reach(label: Label) -> Box:
    """The room a label takes."""
    long, high = len(label.text) * CHAR / 2 + 0.1, 0.65
    dx, dy = (high, long) if label.upright else (long, high)
    return label.x - dx, label.y - dy, label.x + dx, label.y + dy


def _around(boxes: list[Box]) -> Box:
    return (
        min(b[0] for b in boxes),
        min(b[1] for b in boxes),
        max(b[2] for b in boxes),
        max(b[3] for b in boxes),
    )


def _name_at(pads: list[Pad], body: Box) -> tuple[float, float] | None:
    """Room for the part's name between its pads, inside its outline."""
    x0, y0, x1, y1 = body
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    for y in (cy, cy - 3, cy + 3):
        clear = all(abs(p.x - cx) > p.w / 2 + 1.5 or abs(p.y - y) > p.h / 2 + 0.8 for p in pads)
        if clear and x1 - x0 > 3.2 and y0 + 0.9 < y < y1 - 0.9:
            return cx, y
    return None


def _drawing(shape: dict[str, Any], body: Box) -> list[list[tuple[float, float]]]:
    x0, y0, x1, y1 = body
    kind = shape.get("outline")
    if kind == "none":
        lines = []
    elif kind is None:
        lines = [[(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)]]
    else:
        cx, r = (x0 + x1) / 2, (x1 - x0) / 2
        cy = y0 + r
        turn = [(cx + r * math.sin(a), cy - r * math.cos(a)) for a in (math.tau * n / 36 for n in range(37))]
        if kind == "flat":
            half = math.sqrt(max(0.0, r**2 - (y1 - cy) ** 2))
            arc = [p for p in turn[18:36] + turn[:19] if p[1] < y1]
            turn = [(cx - half, y1), *arc, (cx + half, y1), (cx - half, y1)]
        lines = [turn]
    return lines + [[(a, b), (c, d)] for a, b, c, d in shape.get("lines", [])]


@functools.cache
def _build(part_id: str, footprint_id: str) -> Footprint:
    part, entry = get_part(part_id), _entry(part_id) or {}
    wires = _WIRES.fullmatch(footprint_id)
    if wires:
        shape = _wire_shape(wires[1], int(wires[2]))
        entry = entry if entry.get("wires") else {"sources": entry.get("sources", [])}
    else:
        shape = _data()["packages"][footprint_id]
    pins = _pins(part, entry, wires is not None)
    raw = _raw_pads(shape)
    body: Box = tuple(float(v) for v in shape["body"])  # type: ignore[assignment]
    pads = [
        Pad(number=n, pin=pins.get(n), x=x, y=y, w=w, h=h, shape="rect" if i == 0 or w != h else "circle",
            drill=shape.get("drill", 0))
        for i, (n, x, y, w, h) in enumerate(raw)
    ]  # fmt: skip
    drawn = [float(v) for row in shape.get("courtyards", [shape.get("courtyard")]) for v in row]
    courts: list[Box] = [
        (drawn[i], drawn[i + 1], drawn[i + 2], drawn[i + 3]) for i in range(0, len(drawn), 4)
    ]
    labels = []
    if wires:
        narrow = shape["wires"] < 4
        for pad in pads:
            text = (pad.pin or "")[:8]
            upright = narrow or len(text) * CHAR > shape["wires"]
            half = len(text) * CHAR / 2 if upright else 0.5
            labels.append(Label(x=pad.x, y=body[1] - 0.4 - half, text=text, upright=upright))
    else:
        dual = "dual" in shape or footprint_id.startswith("module")
        labels = [_side_label(str(n), str(t), pads, body, dual) for n, t in entry.get("marks", {}).items()]
        for text in shape.get("texts", []):
            x, y, words = text.split(" ", 2)
            labels.append(Label(x=float(x), y=float(y), text=words))
    dot = None
    if not wires and len(pads) > 2 and not footprint_id.startswith("module"):
        dot = (pads[0].x - pads[0].w / 2 - 0.5, pads[0].y)
        courts = [_around([courts[0], (dot[0] - 0.3, dot[1], dot[0], dot[1])])]
    if len(courts) == 1:
        courts = [_around([courts[0], *(_reach(t) for t in labels)])]
    else:  # headers with room between them: everything belongs to the nearest one
        for t in labels:
            near = min(range(len(courts)), key=lambda n: abs((courts[n][0] + courts[n][2]) / 2 - t.x))
            courts[near] = _around([courts[near], _reach(t)])
    name_at = _name_at(pads, body) if len(courts) == 1 else None
    if name_at is None:
        x0, _, x1, y1 = courts[0]
        name_at = (x0 + x1) / 2, y1 + 0.5
        courts[0] = _around([courts[0], (name_at[0] - 1.5, y1, name_at[0] + 1.5, y1 + 1.1)])
    whole = _around(courts)
    # Keeps pad 1 on the grid wherever the origin is on it.
    x1, y1 = pads[0].x, pads[0].y
    dx = x1 + round(((whole[0] + whole[2]) / 2 - x1) / GRID) * GRID
    dy = y1 + round(((whole[1] + whole[3]) / 2 - y1) / GRID) * GRID

    def moved(box: Box) -> Box:
        return tuple(round(v - d, 4) for v, d in zip(box, (dx, dy, dx, dy), strict=True))  # type: ignore[return-value]

    def at(point: tuple[float, float]) -> tuple[float, float]:
        return round(point[0] - dx, 4), round(point[1] - dy, 4)

    for item in (*pads, *labels):
        item.x, item.y = round(item.x - dx, 4), round(item.y - dy, 4)
    return Footprint(
        id=footprint_id,
        name=shape["name"],
        pads=pads,
        body=moved(body),
        drawing=[[at(p) for p in line] for line in _drawing(shape, body)],
        dot=dot and at(dot),
        name_at=at(name_at),
        courtyards=[moved(c) for c in courts],
        labels=labels,
        keep_clear=[moved(tuple(c)) for c in shape.get("keep_clear", [])],
        leaves_board=wires is not None or part.category == "connector",
        for_wires=wires is not None and part.category != "connector",
        sources=[*shape.get("sources", []), *entry.get("sources", [])],
        notes=[*shape.get("notes", []), *entry.get("notes", [])],
        verified=bool(shape.get("sources")) and not entry.get("unverified", False),
    )


def get_footprint(part_id: str, footprint_id: str) -> Footprint | None:
    """A footprint with this part's pins on its pads, or None if it doesn't fit the part."""
    if footprint_id not in {*footprint_choices(part_id), *wire_choices(get_part(part_id))}:
        return None
    return _build(part_id, footprint_id).model_copy(deep=True)
