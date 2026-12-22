"""Automatic schematic placement: supplies left, motors right, small parts next to what they belong to.

Symbol sizes and pin positions mirror `apps/web/src/lib/graph.ts`, which draws them; change both together.
One grid unit is 20 px there. Rotation turns clockwise on screen, where y points down.
"""

import math
import re
from collections import Counter
from dataclasses import dataclass

from forge_core.schemas import Circuit, ComponentInstance, SchematicPosition
from forge_core.units import Quantity
from forge_parts import get_part

_PX = 20.0  # pixels per grid unit
_STEP = 0.5  # the drawing snaps to 10 px
_ROW_GAP = 3.0  # room for the name above a symbol, and for wires
_COLUMN_GAP = 6.0
_LABEL = 3.5  # upright two-pin parts carry their name on the right


@dataclass(frozen=True)
class Box:
    x0: float
    y0: float
    x1: float
    y1: float

    def overlaps(self, other: "Box") -> bool:
        return self.x0 < other.x1 and other.x0 < self.x1 and self.y0 < other.y1 and other.y0 < self.y1


@dataclass(frozen=True)
class Symbol:
    """Outline and pins around the origin before rotation, in grid units."""

    kind: str
    width: float
    height: float
    pins: dict[str, tuple[float, float]]


def symbol_kind(c: ComponentInstance) -> str:
    if len(c.pins) != 2:
        return "chip"
    simple = {"motor": "motor", "switch": "switch", "power": "source"}
    if c.category in simple:
        return simple[c.category]
    if c.category == "semiconductor":
        return "led" if re.search("led|^kingbright-", c.component_id.lower()) else "diode"
    if c.category != "passive":
        return "chip"
    unit = c.value.unit if isinstance(c.value, Quantity) else ""
    for kind, word, letter in (("capacitor", "cap", "F"), ("inductor", "induct", "H")):
        if re.fullmatch(f"[munp]?{letter}", unit) or word in c.component_id.lower():
            return kind
    return "resistor"


def symbol(c: ComponentInstance) -> Symbol:
    kind = symbol_kind(c)
    if kind != "chip":
        big = kind in ("motor", "source")
        half = 2.0 if big else 1.5
        ends = {p.id: (half if i else -half, 0.0) for i, p in enumerate(c.pins)}
        return Symbol(kind, 2 * half, 2.2 if big else 1.2, ends)
    left = [p for p in c.pins if p.kind in ("power_in", "input")]
    right = [p for p in c.pins if p.kind in ("output", "power_out")]
    for pin in c.pins:
        if pin not in left and pin not in right:
            (left if len(left) <= len(right) else right).append(pin)
    height = max(len(left), len(right), 1) * 20 + 20
    chars = max([len(p.name or p.id) for p in c.pins] + [2])
    half = max(40, math.ceil((chars * 8 + 14) / 10) * 10)
    pins = {
        p.id: (side * (half + 10) / _PX, (-height / 2 + 20 + 20 * i) / _PX)
        for side, column in ((-1, left), (1, right))
        for i, p in enumerate(column)
    }
    return Symbol(kind, 2 * half / _PX, height / _PX, pins)


def _turn(x: float, y: float, at: SchematicPosition) -> tuple[float, float]:
    x = -x if at.mirrored else x
    cos, sin = {0: (1, 0), 90: (0, 1), 180: (-1, 0), 270: (0, -1)}[at.rotation]
    return at.x + x * cos - y * sin, at.y + x * sin + y * cos


def pin_positions(c: ComponentInstance) -> dict[str, tuple[float, float]]:
    """Where each pin of a placed component is, in grid units."""
    assert c.position is not None
    return {pin: _turn(x, y, c.position) for pin, (x, y) in symbol(c).pins.items()}


def outline(c: ComponentInstance) -> Box:
    """Bounds of a placed component, pins included."""
    assert c.position is not None
    s, at = symbol(c), c.position
    w, h = (s.height, s.width) if at.rotation % 180 else (s.width, s.height)
    xs, ys = zip(*pin_positions(c).values(), strict=True) if s.pins else ((at.x,), (at.y,))
    return Box(min(at.x - w / 2, *xs), min(at.y - h / 2, *ys), max(at.x + w / 2, *xs), max(at.y + h / 2, *ys))


def _column(c: ComponentInstance) -> int:
    """Left to right: supplies, regulators, controllers and sensors, drivers and transistors, motors."""
    if c.category == "power":
        return 1 if "regulator_type" in get_part(c.component_id).params else 0
    return {"connector": 0, "driver": 3, "semiconductor": 3, "motor": 4}.get(str(c.category), 2)


def arrange(circuit: Circuit, keep: bool = True) -> list[ComponentInstance]:
    """Give every component a position. With `keep`, ones that already have a position stay where they are.

    Returns the components that moved. The result depends only on the circuit.
    """
    before = {c.ref: c.position for c in circuit.components}
    fixed = [c for c in circuit.components if keep and c.position]
    loose = [c for c in circuit.components if not (keep and c.position)]
    nets = {c.ref: {p.pin: n for n in circuit.nets for p in n.pins if p.ref == c.ref} for c in loose}
    small = [c for c in loose if symbol_kind(c) in ("resistor", "capacitor", "inductor", "diode", "led")]
    small_refs = {c.ref for c in small}
    mains = [c for c in circuit.components if c.ref not in small_refs and c not in fixed]
    column = {c.ref: 2 * _column(c) for c in circuit.components if c.ref not in small_refs}
    members: dict[int, list[ComponentInstance]] = {}
    for c in mains:
        members.setdefault(column[c.ref], []).append(c)

    # Each small part joins the main part it shares the most telling net with: signals first, then power.
    # Those on power nets only, such as decoupling capacitors, are spread evenly.
    load: Counter[str] = Counter()
    waiting = list(small)
    anchors: dict[str, str] = {}
    while waiting:
        rest = []
        for c in waiting:
            scores: Counter[str] = Counter()
            for net in nets[c.ref].values():
                worth = {"ground": 0, "power": 10}.get(net.kind, 100)
                for p in net.pins:
                    if worth and p.ref != c.ref and (p.ref in column):
                        scores[p.ref] = max(scores[p.ref], worth - (load[p.ref] if worth == 10 else 0))
            if not scores:
                rest.append(c)
                continue
            anchor = min(scores, key=lambda r: (-scores[r], load[r], r))
            anchors[c.ref] = anchor
            load[anchor] += 1
            column[c.ref] = column[anchor] | 1  # the column of small parts right after the anchor's own
            members.setdefault(column[c.ref], []).append(c)
        if len(rest) == len(waiting):
            for c in rest:  # connected to nothing placed
                column[c.ref] = 5
                members.setdefault(5, []).append(c)
            break
        waiting = rest

    for c in loose:
        rotation = 0
        if c.ref in small_refs:
            kinds = [nets[c.ref][p.id].kind if p.id in nets[c.ref] else "signal" for p in c.pins]
            if "ground" in kinds:
                rotation = 270 if kinds[0] == "ground" else 90
        elif symbol_kind(c) == "source":
            rotation = 90
        c.position = SchematicPosition(x=0, y=0, rotation=rotation)

    x, centre = 0.0, {c.ref: outline(c).y0 for c in fixed}
    for index in sorted(members):
        stack = members[index]

        def wanted(c: ComponentInstance) -> tuple[float, str]:
            if c.ref in anchors:
                return centre.get(anchors[c.ref], 0.0), c.ref
            linked = [
                centre[p.ref]
                for net in nets[c.ref].values()
                if net.kind == "signal"
                for p in net.pins
                if p.ref in centre and p.ref != c.ref
            ]
            return (sum(linked) / len(linked) if linked else 0.0), c.ref

        stack.sort(key=wanted)
        boxes = {c.ref: outline(c) for c in stack}
        width = max(b.x1 - b.x0 for b in boxes.values())
        labels = (
            _LABEL
            if any(c.ref in small_refs and c.position.rotation % 180 for c in stack if c.position)
            else 0
        )
        y = 0.0
        for c in stack:
            box, at = boxes[c.ref], c.position
            assert at is not None
            top = max(y, _snap(wanted(c)[0])) if c.ref in anchors else y
            c.position = at.model_copy(
                update={"x": _snap(x + width / 2 - (box.x0 + box.x1) / 2), "y": _snap(top - box.y0)}
            )
            while clash := next((f for f in fixed if _crowds(c, f)), None):
                moved = outline(clash).y1 + _ROW_GAP - outline(c).y0 + _STEP
                c.position = c.position.model_copy(update={"y": _snap(c.position.y + moved)})
            placed = outline(c)
            centre[c.ref] = placed.y0
            y = placed.y1 + _ROW_GAP
        x += width + labels + _COLUMN_GAP
    changed = [c for c in circuit.components if c.position != before[c.ref]]
    if changed:
        for net in circuit.nets:
            net.route = []
    return changed


def _crowds(c: ComponentInstance, other: ComponentInstance) -> bool:
    a, b = outline(c), outline(other)
    return Box(a.x0 - 1, a.y0 - _ROW_GAP / 2, a.x1 + 1, a.y1 + _ROW_GAP / 2).overlaps(b)


def _snap(value: float) -> float:
    return math.ceil(value / _STEP - 1e-9) * _STEP
