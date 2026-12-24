"""Compares a finished breadboard plan with its circuit, without trusting the program that made it.

It reads the plan like a person who builds from it: only the names of the holes count. It joins the holes by
the metal strips of a real breadboard, adds the wires and the legs, and looks what is connected.
"""

import math
import re

from forge_core.schemas import Circuit, Model
from forge_parts.footprints import footprint_choices, get_footprint, row_module
from pydantic import Field

from forge_electronics.breadboard import BOARD_STEP, BreadboardPlan, HoleAt, PartOnBreadboard

_NAME = re.compile(r"([a-j])([1-9]\d?)")
# Its own table of the holes, so that a mistake in the planner's doesn't go unseen.
_COLUMNS = {"half": 30, "full": 63}
_LINES = {row: y for row, y in zip("abcdefghij", (0, 1, 2, 3, 4, 7, 8, 9, 10, 11), strict=True)}
_RAIL_LINES = {("-", "a"): -2.6, ("+", "a"): -3.6, ("+", "j"): 13.6, ("-", "j"): 14.6}
_STEP = 2.54
_SOFT = {
    "resistor": (7, 13),
    "diode": (7, 13),
    "disc": (2, 8),
    "can": (2, 6),
    "led": (2, 3),
    "thermistor": (2, 13),
    "photocell": (2, 6),
    "buzzer": (6, 8.5),
    "tilt": (2, 6),
}  # mm


class BreadboardReport(Model):
    ok: bool
    connections: int = Field(description="Connections between pins that the circuit asks for")
    missing: list[str] = Field(default_factory=list, description="Pins that should be connected and aren't")
    shorts: list[str] = Field(default_factory=list, description="Pins that are connected and shouldn't be")
    mistakes: list[str] = Field(
        default_factory=list, description="Holes that don't exist or are used twice, and parts that don't fit"
    )


def _place(hole: HoleAt, size: str) -> tuple[float, float] | None:
    """Where a hole is, in steps of 2.54 mm, or None if there is no such hole."""
    if hole.beside_row:
        sign, near = hole.name[0], hole.near or 0
        first, last = (1, 29) if size == "half" else (3, 61)
        if hole.name not in ("+ rail", "- rail") or not first <= near <= last or (near - first) % 6 == 5:
            return None
        return near + (0.5 if size == "half" else 0), _RAIL_LINES[sign, hole.beside_row]
    found = _NAME.fullmatch(hole.name)
    if not found or int(found[2]) > _COLUMNS[size]:
        return None
    return int(found[2]), _LINES[found[1]]


def _metal(hole: HoleAt, size: str, whole_rails: bool) -> str:
    """The piece of metal below a hole."""
    if hole.beside_row:
        half = "" if whole_rails or size == "half" or (hole.near or 0) <= 32 else " right"
        return f"{hole.board} {hole.name} {hole.beside_row}{half}"
    return f"{hole.board} {'low' if hole.name[0] in 'abcde' else 'high'} {hole.name[1:]}"


def _centred(points: list[tuple[str, float, float]]) -> list[tuple[str, float, float]]:
    cx, cy = (math.fsum(v) / len(points) for v in ([p[1] for p in points], [p[2] for p in points]))
    return sorted((n, x - cx, y - cy) for n, x, y in points)


def _shape_mistake(part: PartOnBreadboard, size: str) -> str | None:
    """Whether the real part can stand in these holes, seen from above."""
    at = {leg.pad: _place(leg.hole, size) for leg in part.legs}
    known = {pad: p for pad, p in at.items() if p}
    if part.form in _SOFT:
        a, b = known.values()
        low, high = _SOFT[part.form]
        gap = math.dist(a, b) * _STEP
        return None if low <= gap <= high else f"{part.ref} doesn't reach: its holes are {gap:.0f} mm apart"
    if module := row_module(part.component_id):
        pins = module.pins if module.pins_at == "bottom" else module.pins[::-1]
        order = [leg.pin for leg in sorted(part.legs, key=lambda leg: known[leg.pad])]
        xs = sorted(x for x, _ in known.values())
        if {leg.hole.name[0] for leg in part.legs} != {"j"}:
            return f"{part.ref} covers the holes beside its pins"
        straight = len({y for _, y in known.values()}) == 1 and xs[-1] - xs[0] == len(xs) - 1
        return None if order == pins and straight else f"the pins of {part.ref} aren't in their order"
    shapes = [get_footprint(part.component_id, f) for f in footprint_choices(part.component_id)]
    shape = next((s for s in shapes if s and s.pads[0].drill), None)
    if shape is None or not {p.number for p in shape.pads} == at.keys():
        return f"{part.ref} doesn't have these pins"
    if any(p.pin != next(leg.pin for leg in part.legs if leg.pad == p.number) for p in shape.pads if p.pin):
        return f"the pins of {part.ref} have the wrong names"
    want = [(p.number, p.x / _STEP, -p.y / _STEP) for p in shape.pads]
    real = _centred([(leg.pad, *(_place(leg.hole, size) or (0.0, 0.0))) for leg in part.legs])
    for cos, sin in ((1, 0), (0, 1), (-1, 0), (0, -1)):  # turned, but never mirrored
        now = _centred([(n, x * cos - y * sin, x * sin + y * cos) for n, x, y in want])
        # Sorted, so that two legs with the same number may change places, as on a button.
        if all(a[0] == b[0] and math.dist(a[1:], b[1:]) < 0.45 for a, b in zip(now, real, strict=True)):
            return None
    return f"{part.ref} doesn't fit in its holes"


def _hidden(plan: BreadboardPlan, users: dict[str, HoleAt]) -> list[str]:
    """Used holes below the body of another part. Nobody could get a wire in there."""
    out = []
    for part in plan.parts:
        x0, y0, x1, y1 = part.body
        own = {leg.hole.key for leg in part.legs}
        for key, hole in users.items():
            x, y = _place(hole, plan.size) or (math.inf, 0)
            y -= (hole.board - 1) * BOARD_STEP
            if key not in own and x0 + 0.1 < x < x1 - 0.1 and y0 + 0.1 < y < y1 - 0.1:
                out.append(f"{part.ref} covers {hole.name}, which is used")
    return out


def _touching(plan: BreadboardPlan, users: dict[str, HoleAt]) -> list[str]:
    """Bare legs that lie over a hole in which something else is."""
    out = []
    for part in plan.parts:
        if part.form not in _SOFT:
            continue
        (a, b), board = [_place(leg.hole, plan.size) for leg in part.legs], part.legs[0].hole.board
        own = {leg.hole.key for leg in part.legs}
        for key, hole in users.items():
            p = _place(hole, plan.size)
            if a and b and p and key not in own and hole.board == board:
                detour = math.dist(a, p) + math.dist(p, b) - math.dist(a, b)
                if detour < 0.1:
                    out.append(f"the legs of {part.ref} lie over {hole.name}, which is used")
    return out


class _Groups:
    def __init__(self) -> None:
        self.up: dict[str, str] = {}

    def find(self, x: str) -> str:
        while self.up.setdefault(x, x) != x:
            x = self.up[x]
        return x

    def join(self, a: str, b: str) -> None:
        self.up[self.find(a)] = self.find(b)


def _joined(plan: BreadboardPlan, whole_rails: bool) -> tuple[_Groups, dict[str, str]]:
    """What is connected, and a piece of metal or a name for every pin."""
    groups, pins = _Groups(), {}
    for part in plan.parts:
        for leg in part.legs:
            # Legs with the same pin name are connected inside the part, like the GND pins of a module.
            name = f"{part.ref}.{leg.pin or f'(pad {leg.pad})'}"
            pins[name] = name
            groups.join(name, _metal(leg.hole, plan.size, whole_rails))
    for wire in plan.wires:
        ends = []
        for end in (wire.a, wire.b):
            if end.hole:
                ends.append(_metal(end.hole, plan.size, whole_rails))
            else:
                name = f"{end.ref}.{end.pin}"
                pins[name] = name
                ends.append(name)
        groups.join(*ends)
    return groups, pins


def compare(plan: BreadboardPlan, circuit: Circuit) -> BreadboardReport:
    out = BreadboardReport(ok=False, connections=0)
    known = {c.ref: c for c in circuit.components}
    on = {p.ref for p in plan.parts}
    beside = {b.ref for b in plan.beside}
    for ref in known.keys() - on - beside:
        out.mistakes.append(f"{ref} is missing in the plan")
    for ref in (on | beside) - known.keys():
        out.mistakes.append(f"{ref} isn't in the circuit")
    for ref in on & beside:
        out.mistakes.append(f"{ref} is on the breadboard and beside it")
    if len(on) != len(plan.parts):
        out.mistakes.append("a part is in the plan twice")

    holes = [(f"{p.ref}.{leg.pin or leg.pad}", leg.hole) for p in plan.parts for leg in p.legs]
    holes += [
        (f"a wire of {w.net}", end.hole) for w in plan.wires for end in (w.a, w.b) if end.hole is not None
    ]
    users: dict[str, str] = {}
    for who, hole in holes:
        if _place(hole, plan.size) is None or not 1 <= hole.board <= plan.boards:
            out.mistakes.append(f"{who}: there is no hole {hole.name}")
        elif before := users.get(hole.key):
            out.mistakes.append(f"hole {hole.name} is used twice, by {before} and {who}")
        users[hole.key] = who
    for w in plan.wires:
        for end in (w.a, w.b):
            if end.hole is None and (
                end.ref not in beside or end.pin not in {p.id for p in known[end.ref].pins}
            ):
                out.mistakes.append(f"a wire goes to {end.ref}.{end.pin}, which isn't beside the breadboard")
    if not out.mistakes:
        for part in plan.parts:
            item = known[part.ref]
            if item.component_id != part.component_id:
                out.mistakes.append(f"{part.ref} is another part in the circuit")
            elif problem := _shape_mistake(part, plan.size):
                out.mistakes.append(problem)
        at = {hole.key: hole for _, hole in holes}
        out.mistakes += _touching(plan, at) + _hidden(plan, at)
    if out.mistakes:
        return out

    # Wires must be enough if the rails are interrupted, and may not be too many if they aren't.
    apart, _ = _joined(plan, whole_rails=False)
    whole, pins = _joined(plan, whole_rails=True)
    net_of: dict[str, str] = {}
    for net in circuit.nets:
        names = [f"{p.ref}.{p.pin}" for p in net.pins]
        net_of |= dict.fromkeys(names, net.name)
        out.connections += max(0, len(names) - 1)
        first = apart.find(names[0]) if names else ""
        out.missing += [f"{names[0]} and {n} ({net.name})" for n in names[1:] if apart.find(n) != first]
    together: dict[str, list[str]] = {}
    for name in pins:
        together.setdefault(whole.find(name), []).append(name)
    for names in together.values():
        one: dict[str, str] = {}
        for name in names:
            one.setdefault(net_of.get(name, name), name)
        if len(one) > 1:
            out.shorts.append(" and ".join(one.values()))
    out.ok = not out.missing and not out.shorts
    return out
