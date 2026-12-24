"""Compares a finished board with its circuit, without trusting the program that drew it.

It reads the `.kicad_pcb` text as a board maker's program would, looks which copper touches which, ignoring
the net names in the file, and compares that with the circuit. The filled ground area isn't looked at: KiCad
does that.
"""

import math
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any

from forge_core.schemas import Circuit, Model
from pydantic import Field

from forge_electronics.kicad import pad_numbers

_TOKEN = re.compile(r'"((?:[^"\\]|\\.)*)"|([()])|([^\s()"]+)')
_TOUCH = 1e-3  # mm
_FAR = 3.0  # mm: gaps larger than this aren't looked for

Point = tuple[float, float]


class PadName(Model):
    ref: str
    pin: str
    pad: int = Field(description="Which pad of the part, counted from 0")
    x: float
    y: float


class MissingLink(Model):
    """Two pads that the circuit connects and the copper doesn't."""

    net: str
    a: PadName
    b: PadName


class CopperReport(Model):
    missing: list[MissingLink] = Field(default_factory=list)
    shorts: list[str] = Field(default_factory=list, description="Nets that touch and shouldn't")
    smallest_gap: float | None = Field(default=None, description="mm between copper that isn't connected")
    tight: list[tuple[str, str]] = Field(
        default_factory=list, description="Nets whose copper is closer together than allowed"
    )
    connections: int = Field(description="Connections between pads that the circuit asks for")


def parse(text: str) -> list[Any]:
    """An s-expression as nested lists. Quoted words come as they are, without the quotes."""
    stack: list[list[Any]] = [[]]
    for quoted, bracket, word in _TOKEN.findall(text):
        if bracket == "(":
            stack.append([])
        elif bracket == ")":
            done = stack.pop()
            stack[-1].append(done)
        else:
            stack[-1].append(word or re.sub(r"\\(.)", r"\1", quoted))
    if len(stack) != 1:
        raise ValueError("the file ends too early")
    return stack[0][0]


def _all(node: list[Any], name: str) -> Iterator[list[Any]]:
    return (x for x in node if isinstance(x, list) and x and x[0] == name)


def _numbers(node: list[Any], name: str) -> list[float]:
    return [float(v) for v in next(_all(node, name))[1:]]


@dataclass
class _Copper:
    core: list[Point]  # a point, a line or four corners
    radius: float
    layers: frozenset[str]
    pad: tuple[str, str, int] | None = None  # ref, number in the file, position
    net: str = ""  # as the file says; only used to name things
    box: tuple[float, float, float, float] = field(init=False)

    def __post_init__(self) -> None:
        xs, ys, r = [p[0] for p in self.core], [p[1] for p in self.core], self.radius
        self.box = min(xs) - r, min(ys) - r, max(xs) + r, max(ys) + r

    @property
    def middle(self) -> Point:
        return sum(p[0] for p in self.core) / len(self.core), sum(p[1] for p in self.core) / len(self.core)


def _read(text: str) -> list[_Copper]:
    board = parse(text)
    both = frozenset(("F.Cu", "B.Cu"))
    names = {n[1]: n[2] for n in _all(board, "net")}

    def net(node: list[Any]) -> str:
        found = next(_all(node, "net"), None)
        return names.get(found[1], "").removeprefix("/") if found else ""

    out = []
    for footprint in _all(board, "footprint"):
        fx, fy, *turn = _numbers(footprint, "at")
        angle = math.radians(turn[0] if turn else 0)
        ref = next(p[2] for p in _all(footprint, "property") if p[1] == "Reference")
        for n, pad in enumerate(_all(footprint, "pad")):
            if pad[2] == "np_thru_hole":
                continue
            px, py, *own = _numbers(pad, "at")
            x = fx + px * math.cos(angle) + py * math.sin(angle)
            y = fy - px * math.sin(angle) + py * math.cos(angle)
            w, h = _numbers(pad, "size")
            layers = (
                both
                if pad[2] == "thru_hole"
                else frozenset(x for x in next(_all(pad, "layers")) if x in both)
            )
            if pad[3] == "circle":
                core, radius = [(x, y)], w / 2
            else:
                a = math.radians(own[0] if own else 0)
                corners = ((-w / 2, -h / 2), (w / 2, -h / 2), (w / 2, h / 2), (-w / 2, h / 2))
                core = [
                    (x + u * math.cos(a) + v * math.sin(a), y - u * math.sin(a) + v * math.cos(a))
                    for u, v in corners
                ]
                radius = 0.0
            out.append(_Copper(core, radius, layers, (ref, pad[1], n), net(pad)))
    for s in _all(board, "segment"):
        (ax, ay), (bx, by) = _numbers(s, "start"), _numbers(s, "end")
        layer = frozenset([next(_all(s, "layer"))[1]])
        out.append(_Copper([(ax, ay), (bx, by)], _numbers(s, "width")[0] / 2, layer, net=net(s)))
    for v in _all(board, "via"):
        x, y = _numbers(v, "at")
        out.append(_Copper([(x, y)], _numbers(v, "size")[0] / 2, both, net=net(v)))
    return out


def _to_line(p: Point, a: Point, b: Point) -> float:
    dx, dy = b[0] - a[0], b[1] - a[1]
    length = dx * dx + dy * dy
    t = max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / length)) if length else 0.0
    return math.hypot(p[0] - a[0] - t * dx, p[1] - a[1] - t * dy)


def _sides(core: list[Point]) -> list[tuple[Point, Point]]:
    if len(core) == 1:
        return [(core[0], core[0])]
    if len(core) == 2:
        return [(core[0], core[1])]
    return [(core[n], core[(n + 1) % len(core)]) for n in range(len(core))]


def _cross(a: Point, b: Point, c: Point, d: Point) -> bool:
    def side(p: Point, q: Point, r: Point) -> float:
        return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])

    return side(a, b, c) * side(a, b, d) < 0 and side(c, d, a) * side(c, d, b) < 0


def _inside(p: Point, core: list[Point]) -> bool:
    if len(core) < 3:
        return False
    turns = [(b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0]) for a, b in _sides(core)]
    return all(t >= 0 for t in turns) or all(t <= 0 for t in turns)


def _gap(a: _Copper, b: _Copper) -> float:
    if _inside(a.core[0], b.core) or _inside(b.core[0], a.core):
        return -a.radius - b.radius
    best = math.inf
    for p, q in _sides(a.core):
        for r, s in _sides(b.core):
            if _cross(p, q, r, s):
                return -a.radius - b.radius
            best = min(best, _to_line(p, r, s), _to_line(q, r, s), _to_line(r, p, q), _to_line(s, p, q))
    return best - a.radius - b.radius


def compare(
    text: str,
    circuit: Circuit,
    offset: float,
    left_out: Mapping[str, str] | None = None,
    clearance: float = 0.0,
) -> CopperReport:
    """What the copper in a `.kicad_pcb` connects, against what the circuit wants. `offset` is the place of
    the board's corner in the file."""
    copper = _read(text)
    parent = list(range(len(copper)))

    def find(n: int) -> int:
        while parent[n] != n:
            parent[n] = parent[parent[n]]
            n = parent[n]
        return n

    order = sorted(range(len(copper)), key=lambda n: copper[n].box[0])
    close: list[tuple[float, int, int]] = []
    active: list[int] = []
    for n in order:
        a = copper[n]
        active = [m for m in active if copper[m].box[2] + _FAR >= a.box[0]]
        for m in active:
            b = copper[m]
            if a.box[1] > b.box[3] + _FAR or b.box[1] > a.box[3] + _FAR or not a.layers & b.layers:
                continue
            gap = _gap(a, b)
            if gap <= _TOUCH:
                parent[find(n)] = find(m)
            else:
                close.append((gap, n, m))
        active.append(n)

    # The circuit's side: which net each pad should be on.
    pin_of = {(c.ref, number): pin for c in circuit.components for pin, number in pad_numbers(c.pins).items()}
    net_of = {(p.ref, p.pin): net.name for net in circuit.nets for p in net.pins}
    on_net: dict[str, list[int]] = {}
    wanted: dict[int, str] = {}
    for n, item in enumerate(copper):
        if item.pad is None:
            continue
        ref, number, _ = item.pad
        pin = pin_of.get((ref, number))
        net = net_of.get((ref, pin)) if pin else None
        # A pin without a net must not touch anything, so it counts as a net of its own.
        wanted[n] = net or f"{ref}.{pin or number}, which isn't connected"
        if net:
            on_net.setdefault(net, []).append(n)

    islands: dict[int, set[str]] = {}
    for n, net in wanted.items():
        islands.setdefault(find(n), set()).add(net)
    shorts = sorted({" and ".join(sorted(nets)) for nets in islands.values() if len(nets) > 1})

    def name(n: int) -> PadName:
        ref, number, place = copper[n].pad or ("", "", 0)
        x, y = copper[n].middle
        return PadName(
            ref=ref,
            pin=pin_of.get((ref, number), number),
            pad=place,
            x=round(x - offset, 4),
            y=round(y - offset, 4),
        )

    missing = []
    for net, pads in on_net.items():
        groups: dict[int, list[int]] = {}
        for n in pads:
            groups.setdefault(find(n), []).append(n)
        rest = list(groups.values())
        have = rest.pop(0)
        while rest:  # the shortest line to the next group, like the threads in a KiCad board
            _, a, b, k = min(
                (math.dist(copper[a].middle, copper[b].middle), a, b, k)
                for k, group in enumerate(rest)
                for a in have
                for b in group
            )
            missing.append(MissingLink(net=net, a=name(a), b=name(b)))
            have += rest.pop(k)
    tight = {
        (min(copper[a].net, copper[b].net), max(copper[a].net, copper[b].net))
        for g, a, b in close
        if g < clearance - _TOUCH
        and find(a) != find(b)
        # Two pads of one part are the business of its footprint.
        and not (copper[a].pad and copper[b].pad and copper[a].pad[0] == copper[b].pad[0])  # type: ignore[index]
    }
    gaps = [g for g, a, b in close if find(a) != find(b)]
    skip = set(left_out or {})
    count = sum(max(0, len(pads) - 1) for pads in on_net.values())
    on_board = {copper[n].pad[0] for n in wanted if copper[n].pad}  # type: ignore[index]
    for net in circuit.nets:  # a part that isn't on the board at all can't be connected either
        for p in net.pins:
            if p.ref not in on_board and p.ref not in skip:
                count += 1
    return CopperReport(
        missing=missing,
        shorts=shorts,
        smallest_gap=round(min(gaps), 3) if gaps else None,
        tight=sorted(tight),
        connections=count,
    )
