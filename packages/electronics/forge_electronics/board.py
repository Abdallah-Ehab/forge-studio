"""A circuit board made from a circuit: what is on it, how wide its tracks must be, and what fits.

Lengths inside a board are plain numbers in mm. The origin is the board's top left corner seen from above, x
points right and y down. Rotation is anticlockwise in degrees, like KiCad's.
"""

import math
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from typing import Annotated, Literal

from forge_core.schemas import Circuit, ComponentInstance, Id, Model, NetName, Ref, content_hash
from forge_core.units import Quantity, q
from forge_parts import get_part
from forge_parts.footprints import Box, Footprint, footprint_choices, get_footprint, wire_choices
from pydantic import Field

from forge_electronics.circuit import param, quantity
from forge_electronics.validation import validate_circuit

SAFE_VOLTS = 60.0
SAFE_SOURCE = (
    "https://psu.deltaww.com/uploads_delta/69918fa69bcdcWhatistheDifferenceBetweenSELV,PELVandES1inACDCPower"
    "Supplies.pdf"
)
WIDTH_SOURCE = "https://www.nextpcb.com/blog/pcb-trace-width-calculator-ipc-2221-guide"
HEATING = 10.0  # degrees C that a track may warm up
COPPER = 0.035  # mm: 1 oz per square foot
_MCU_AMPS = 1.0  # a microcontroller board and what hangs on its own regulator, if its data doesn't say
MAX_TRACK = 4.0
MAX_SIDE = 300.0
MIN_SIDE = 10.0
MAX_PARTS = 80

Rotation = Literal[0, 90, 180, 270]
Layer = Literal["top", "bottom"]
RulesId = Literal["board_maker", "home_etching"]
Point = tuple[float, float]


@dataclass(frozen=True)
class Rules:
    """Limits for the drawing, in mm. They are looser than what the sources allow, for some margin."""

    id: RulesId
    name: str
    clearance: float
    track: float
    via: float
    via_drill: float
    edge: float  # copper to the edge of the board
    hole_gap: float  # between the walls of two holes
    ring: float
    top_cost: float  # how much worse a track on the top is than one on the bottom
    sources: tuple[str, ...]


RULES: dict[RulesId, Rules] = {
    "board_maker": Rules(
        "board_maker", "Ordered from a board maker", 0.2, 0.3, 0.7, 0.3, 0.5, 0.5, 0.15, 1.0,
        (
            "https://jlcpcb.com/capabilities/pcb-capabilities",
            "https://www.pcbway.com/capabilities.html",
            "https://docs.oshpark.com/services/two-layer/",
        ),
    ),
    "home_etching": Rules(
        "home_etching", "Etched at home", 0.5, 0.5, 1.7, 0.7, 1.0, 0.6, 0.3, 4.0,
        ("https://www.auckland.ac.nz/assets/engineering/ece/documents/ece-altium-design-guide.pdf",),
    ),
}  # fmt: skip


class BoardPart(Model):
    ref: Ref
    component_id: Id
    footprint: str
    x: float
    y: float
    rotation: Rotation = 0
    fixed: bool = Field(default=False, description="Placed by hand, so automatic placement leaves it alone")


class BoardHole(Model):
    x: float
    y: float
    diameter: float = 3.2


class Track(Model):
    net: NetName
    layer: Layer
    width: float
    points: list[Point]


class Via(Model):
    net: NetName
    x: float
    y: float
    diameter: float
    drill: float


class Board(Model):
    """Saved in `electronics/board.json`."""

    width: float
    height: float
    rules: RulesId = "board_maker"
    parts: list[BoardPart] = Field(default_factory=list)
    holes: list[BoardHole] = Field(default_factory=list)
    tracks: list[Track] = Field(default_factory=list)
    vias: list[Via] = Field(default_factory=list)
    ground_pour: bool = Field(default=True, description="Fill the free area of both sides with ground")
    left_out: dict[Ref, str] = Field(default_factory=dict, description="Parts not on the board, and why")
    currents: dict[NetName, Annotated[float, Field(gt=0)]] = Field(
        default_factory=dict, description="Currents in A that the user set, instead of Forge's estimate"
    )
    circuit: Circuit = Field(description="The circuit it was made from")
    routed: bool = Field(default=False, description="The router has run since the last change")

    def part(self, ref: str) -> BoardPart | None:
        return next((p for p in self.parts if p.ref == ref), None)


# --- Geometry -------------------------------------------------------------------------------------


def turned(x: float, y: float, rotation: int) -> Point:
    cos, sin = {0: (1, 0), 90: (0, 1), 180: (-1, 0), 270: (0, -1)}[rotation]
    return x * cos + y * sin, -x * sin + y * cos


def turned_box(box: Box, rotation: int) -> Box:
    (ax, ay), (bx, by) = turned(box[0], box[1], rotation), turned(box[2], box[3], rotation)
    return min(ax, bx), min(ay, by), max(ax, bx), max(ay, by)


def shifted(box: Box, x: float, y: float) -> Box:
    return box[0] + x, box[1] + y, box[2] + x, box[3] + y


@dataclass(frozen=True)
class PlacedPad:
    ref: str
    number: str
    pin: str | None
    net: str | None
    x: float
    y: float
    w: float
    h: float
    round: bool
    drill: float


def shape_of(part: BoardPart) -> Footprint:
    shape = get_footprint(part.component_id, part.footprint)
    if shape is None:
        raise ValueError(f"{part.ref}: footprint {part.footprint} doesn't fit {part.component_id}")
    return shape


def nets_of(circuit: Circuit) -> dict[tuple[str, str], str]:
    return {(p.ref, p.pin): n.name for n in circuit.nets for p in n.pins}


def placed_pads(board: Board) -> list[PlacedPad]:
    nets = nets_of(board.circuit)
    out = []
    for part in board.parts:
        for pad in shape_of(part).pads:
            x, y = turned(pad.x, pad.y, part.rotation)
            w, h = (pad.w, pad.h) if part.rotation % 180 == 0 else (pad.h, pad.w)
            net = nets.get((part.ref, pad.pin)) if pad.pin else None
            out.append(
                PlacedPad(
                    part.ref, pad.number, pad.pin, net, round(part.x + x, 4), round(part.y + y, 4), w, h,
                    pad.shape == "circle", pad.drill,
                )
            )  # fmt: skip
    return out


def courtyards(part: BoardPart) -> list[Box]:
    return [shifted(turned_box(c, part.rotation), part.x, part.y) for c in shape_of(part).courtyards]


def overlap(a: Box, b: Box) -> float:
    """How far two boxes reach into each other, 0 if they don't."""
    return max(0.0, min(min(a[2], b[2]) - max(a[0], b[0]), min(a[3], b[3]) - max(a[1], b[1])))


def hole_box(hole: BoardHole) -> Box:
    r = hole.diameter / 2 + 1.85  # room for the head of the screw, as in KiCad's MountingHole_3.2mm_M3
    return hole.x - r, hole.y - r, hole.x + r, hole.y + r


# --- Currents and widths --------------------------------------------------------------------------


def track_width(amps: float, heating: float = HEATING) -> float:
    """Width in mm of an outside track for this current, from IPC-2221: I = 0.048 dT^0.44 A^0.725, A in
    mil^2."""
    area = (amps / (0.048 * heating**0.44)) ** (1 / 0.725)
    return area * 0.0254**2 / COPPER


@dataclass
class NetNeed:
    net: str
    amps: float | None = None  # None: no estimate, so a thin track
    why: str = ""
    kind: str = "signal"
    width: float = 0.0


def _through(circuit: Circuit, c: ComponentInstance) -> tuple[str, str, float] | None:
    """The nets at both ends of a part that passes a supply's current on, and how much it can take."""
    part = get_part(c.component_id)
    coil = part.spice is not None and part.spice.kind == "primitive" and part.spice.name == "L"
    diode = (
        part.category == "semiconductor" and {p.id for p in c.pins} == {"A", "K"} and "LED" not in part.name
    )
    if not coil and not diode and part.category != "switch":
        return None
    nets = nets_of(circuit)
    ends = [n for p in c.pins if (n := nets.get((c.ref, p.id)))]
    limit = quantity(c, part, "max_current", "A")
    return (ends[0], ends[1], limit or math.inf) if len(ends) == 2 and ends[0] != ends[1] else None


def _supply_load(
    circuit: Circuit, source: str, net_name: str, known: float, unknown: list[str]
) -> float | None:
    """What a supply has to give in the worst case, or None if some part on it could take anything."""
    supply = next(c for c in circuit.components if c.ref == source)
    volts = quantity(supply, get_part(supply.component_id), "output_voltage", "V")
    net = next(n for n in circuit.nets if n.name == net_name)
    total = known
    for c in circuit.components:
        pins = {p.pin for p in net.pins if p.ref == c.ref}
        if not pins or c.ref == source or c.component_id.startswith("capacitor"):
            continue
        part = get_part(c.component_id)
        if c.ref in unknown:
            if part.category != "mcu":
                return None
            total += _MCU_AMPS
        elif part.category == "switch":
            total += quantity(c, part, "max_current", "A") or math.inf
        elif part.spice and part.spice.kind == "primitive" and part.spice.name == "R" and volts:
            total += volts / max(1e-3, quantity(c, part, "value", "ohm") or 0)
        elif not any(
            p.id in pins and p.kind in ("power_in", "input", "output", "bidirectional") for p in c.pins
        ):
            return None
    return total if math.isfinite(total) else None


def motor_amps(c: ComponentInstance) -> float | None:
    """The largest current of a motor that its data gives. None for other parts too."""
    part = get_part(c.component_id)
    names = ("stall_current", "load_current", "rated_current", "running_current")
    if part.category != "motor":
        return None
    if part.params.get("motor_type") == "bldc":
        names = ("max_current", *names)
    return next((a for name in names if (a := quantity(c, part, name, "A"))), None)


def _controllers(circuit: Circuit) -> dict[str, tuple[float, list[str]]]:
    """For every net that feeds speed controllers of brushless motors: their largest currents together."""
    out: dict[str, tuple[float, list[str]]] = {}
    for c in circuit.components:
        part = get_part(c.component_id)
        if not part.spice or part.spice.name != "forge_esc":
            continue
        net = next((n for n in circuit.nets if any(p.ref == c.ref and p.pin == "BAT+" for p in n.pins)), None)
        if net and (amps := quantity(c, part, "max_current", "A")):
            before, refs = out.get(net.name, (0.0, []))
            out[net.name] = (before + amps, [*refs, c.ref])
    return out


def net_needs(board: Board) -> dict[str, NetNeed]:
    """The current and width of every net. Estimates are worst cases from the parts' data, not
    measurements."""
    circuit, rules = board.circuit, RULES[board.rules]
    needs = {n.name: NetNeed(n.name, kind=n.kind) for n in circuit.nets}
    grounds = [n for n in needs.values() if n.kind == "ground"]

    def raise_to(net: str, amps: float | None, why: str) -> None:
        need = needs.get(net)
        if need and amps and amps > (need.amps or 0):
            need.amps, need.why = amps, why

    total = 0.0
    for b in validate_circuit(circuit).power_budget:
        limit = b.capacity.m_as("A") if b.capacity else None
        load = _supply_load(circuit, b.source, b.net, b.load.m_as("A"), b.unknown_loads)
        guessed = (
            "" if load is None or not b.unknown_loads else f", with 1 A for {', '.join(b.unknown_loads)}"
        )
        why = f"worst-case load of {b.source}{guessed}"
        if limit and (load is None or load > limit):
            load, why = limit, f"the most that {b.source} can give"
        raise_to(b.net, load, why)
        total = max(total, load or 0)
    for r in circuit.rails:
        if r.max_current:
            raise_to(r.net, r.max_current.m_as("A"), "the current budget of the rail")
    for c in circuit.components:
        part = get_part(c.component_id)
        if part.category != "motor":
            continue
        amps = motor_amps(c)
        for net in circuit.nets:
            pins = {p.pin for p in net.pins if p.ref == c.ref}
            if (
                any(p.id in pins and p.kind in ("passive", "power_in") for p in c.pins)
                and net.kind != "ground"
            ):
                raise_to(net.name, amps, f"worst-case current of {c.ref}")
                total = max(total, amps or 0)
    for name, (amps, refs) in _controllers(circuit).items():
        raise_to(name, amps, f"worst-case current of {', '.join(refs)}")
        total = max(total, amps)
    links = [t for c in circuit.components if (t := _through(circuit, c))]
    grounded = {g.net for g in grounds}
    for _ in links:
        for a, b, limit in links:
            for one, other in ((a, b), (b, a)):
                if one not in grounded and other not in grounded and needs[one].amps:
                    raise_to(other, min(needs[one].amps or 0, limit), needs[one].why)
    for g in grounds:
        raise_to(g.net, total, "the largest current of a supply comes back here")
    for net, amps in board.currents.items():
        if net in needs:
            needs[net].amps, needs[net].why = amps, "set by hand"
    for need in needs.values():
        need.width = rules.track if need.amps is None else max(rules.track, track_width(need.amps))
        need.width = math.ceil(need.width * 20 - 1e-6) / 20  # steps of 0.05 mm
    return needs


def dangerous(circuit: Circuit) -> list[str]:
    """Voltages above what may be touched. Forge designs no boards for those."""
    found = [(f"net {r.net}", r.voltage.m_as("V")) for r in circuit.rails]
    for c in circuit.components:
        part = get_part(c.component_id)
        if part.params.get("supply_kind") == "source":
            found.append((c.ref, quantity(c, part, "output_voltage", "V") or 0))
    return [f"{what} has {volts:g} V" for what, volts in found if abs(volts) > SAFE_VOLTS]


# --- From the circuit to the board ----------------------------------------------------------------


class NoFootprint(Model):
    ref: Ref
    name: str
    choices: list[str] = Field(description="Ids that it can get instead: a place for its wires")


def default_footprint(c: ComponentInstance) -> str | None:
    choices = footprint_choices(c.component_id)
    if not choices:
        return None
    if choices[0] == "can-8":  # the only choice that depends on the value
        farads = param(c, get_part(c.component_id), "value")
        size = farads.m_as("uF") if isinstance(farads, Quantity) else 0
        return "can-5" if size <= 47 else "can-8" if size <= 330 else "can-10"
    return choices[0]


def choices_of(component_id: str) -> list[str]:
    known = footprint_choices(component_id)
    return known + [w for w in wire_choices(get_part(component_id)) if w not in known]


def fingerprint(board_circuit: Circuit) -> str:
    """Changes with everything that matters for the board: parts, values, connections and supplies."""
    c = board_circuit
    return content_hash(
        [
            sorted([p.ref, p.component_id, str(p.value)] for p in c.components),
            sorted([n.name, n.kind, sorted(f"{p.ref}.{p.pin}" for p in n.pins)] for n in c.nets if n.pins),
            sorted([r.net, str(r.voltage), str(r.max_current)] for r in c.rails),
        ]
    )


@dataclass
class Synced:
    placed: list[str] = field(default_factory=list)  # kept in their place
    new: list[str] = field(default_factory=list)
    gone: list[str] = field(default_factory=list)
    missing: list[NoFootprint] = field(default_factory=list)
    unrouted: list[str] = field(default_factory=list)  # nets that lost their tracks


def follow(board: Board, circuit: Circuit) -> Synced:
    """Take over a changed circuit. Parts that are still there keep their place, and connections that are the
    same keep their tracks."""
    out = Synced()
    old_nets = {frozenset((p.ref, p.pin) for p in n.pins): n.name for n in board.circuit.nets}
    before = {p.ref: p for p in board.parts}
    changed: set[str] = set()
    parts = []
    for c in circuit.components:
        if c.ref in board.left_out:
            continue
        old = before.get(c.ref)
        if old and old.component_id == c.component_id:
            parts.append(old)
            out.placed.append(c.ref)
            continue
        changed.add(c.ref)
        shape = default_footprint(c)
        if shape is None:
            part = get_part(c.component_id)
            out.missing.append(NoFootprint(ref=c.ref, name=part.name, choices=wire_choices(part)))
            continue
        at = (old.x, old.y, old.rotation) if old else (0.0, 0.0, 0)
        parts.append(
            BoardPart(
                ref=c.ref, component_id=c.component_id, footprint=shape, x=at[0], y=at[1], rotation=at[2]
            )
        )
        out.new.append(c.ref)
    refs = {c.ref for c in circuit.components}
    out.gone = [ref for ref in before if ref not in {p.ref for p in parts}]
    board.left_out = {ref: why for ref, why in board.left_out.items() if ref in refs}
    names = {
        old: n.name
        for n in circuit.nets
        if (old := old_nets.get(frozenset((p.ref, p.pin) for p in n.pins)))
        and not {p.ref for p in n.pins} & changed
    }
    out.unrouted = sorted({t.net for t in board.tracks} - names.keys())
    board.tracks = [t.model_copy(update={"net": names[t.net]}) for t in board.tracks if t.net in names]
    board.vias = [v.model_copy(update={"net": names[v.net]}) for v in board.vias if v.net in names]
    board.parts = parts
    board.circuit = circuit.model_copy(deep=True)
    board.currents = {n: a for n, a in board.currents.items() if n in {x.name for x in circuit.nets}}
    board.routed = False
    return out


def unroute(board: Board, nets: Iterable[str | None]) -> None:
    gone = set(nets)
    board.tracks = [t for t in board.tracks if t.net not in gone]
    board.vias = [v for v in board.vias if v.net not in gone]
    board.routed = False


# --- Problems that need no KiCad ------------------------------------------------------------------


def part_boxes(board: Board) -> dict[str, list[Box]]:
    """Where no other part may be, also outside the board."""
    return {
        p.ref: courtyards(p) + [shifted(turned_box(c, p.rotation), p.x, p.y) for c in shape_of(p).keep_clear]
        for p in board.parts
    }


def placement_problems(board: Board) -> list[tuple[str, list[str]]]:
    """(problem in words, refs) for parts that collide or stick out."""
    out = []
    boxes = part_boxes(board)
    refs = list(boxes)
    for n, a in enumerate(refs):
        for b in refs[n + 1 :]:
            if any(overlap(x, y) > 0.01 for x in boxes[a] for y in boxes[b]):
                out.append((f"{a} and {b} are too close together", [a, b]))
        if any(overlap(x, hole_box(h)) > 0.01 for x in boxes[a] for h in board.holes):
            out.append((f"{a} is too close to a mounting hole", [a]))
        own = boxes[a][: len(shape_of(board.parts[n]).courtyards)]
        # A connector may reach over the edge, but its pads may not.
        if any(
            x[0] < -0.8 or x[1] < -0.8 or x[2] > board.width + 0.8 or x[3] > board.height + 0.8 for x in own
        ):
            out.append((f"{a} sticks out over the edge of the board", [a]))
    edge = RULES[board.rules].edge
    for p in placed_pads(board):
        x, y = p.w / 2 + edge, p.h / 2 + edge
        if not (x <= p.x <= board.width - x and y <= p.y <= board.height - y):
            text = f"{p.ref} has a pad too close to the edge of the board"
            if text not in [t for t, _ in out]:
                out.append((text, [p.ref]))
    for h in board.holes:
        r = h.diameter / 2 + 1
        if not (r <= h.x <= board.width - r and r <= h.y <= board.height - r):
            out.append(("a mounting hole is too close to the edge of the board", []))
    return out


def crowded_pads(board: Board) -> Iterator[str]:
    """Parts whose own pads are closer together than the rules allow."""
    gap = RULES[board.rules].clearance
    for part in board.parts:
        pads = shape_of(part).pads
        for n, a in enumerate(pads):
            if any(
                a.number != b.number
                and max(abs(a.x - b.x) - (a.w + b.w) / 2, abs(a.y - b.y) - (a.h + b.h) / 2) < gap - 1e-6
                for b in pads[n + 1 :]
            ):
                yield part.ref
                break


def missing_parts(board: Board) -> list[NoFootprint]:
    on = {p.ref for p in board.parts} | board.left_out.keys()
    out = []
    for c in board.circuit.components:
        if c.ref not in on:
            part = get_part(c.component_id)
            out.append(NoFootprint(ref=c.ref, name=part.name, choices=wire_choices(part)))
    return out


def amps(value: float | None) -> Quantity | None:
    return None if value is None else q(round(value, 3), "A")
