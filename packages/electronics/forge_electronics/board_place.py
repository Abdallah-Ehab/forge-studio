"""Automatic placement: simulated annealing on short connections, with connectors at the edge and decoupling
capacitors next to the chip that they serve. The same board always gives the same result."""

import math
import random
from collections.abc import Callable, Collection
from dataclasses import dataclass, field

from forge_parts import get_part
from forge_parts.footprints import GRID, Box

from forge_electronics.board import (
    MAX_SIDE,
    RULES,
    Board,
    BoardHole,
    BoardPart,
    Rotation,
    hole_box,
    nets_of,
    overlap,
    placement_problems,
    shape_of,
    turned,
    turned_box,
)

_SPACE = 0.7  # mm between courtyards that automatic placement likes to keep, for tracks
_CORNER = 4.5  # mm from the edges to a mounting hole
_CHIPS = {"mcu", "driver", "sensor", "power"}
_USB_END = {"module-nano": (0, 1), "module-pico": (0, -1), "module-esp32-devkitc": (0, 1)}


@dataclass
class _Item:
    part: BoardPart
    free: bool
    boxes: list[list[Box]]  # for each rotation / 90
    inside: int  # how many of these boxes have to be on the board
    pads: list[list[tuple[int, float, float]]]
    front: list[tuple[int, int]] | None  # the side that has to face the edge
    pull: float  # how strongly
    middle: list[dict[int, tuple[float, float]]] = field(init=False)  # of the pads on each net

    def __post_init__(self) -> None:
        self.middle = []
        for pads in self.pads:
            nets = {net: [(x, y) for n, x, y in pads if n == net] for net in {p[0] for p in pads}}
            self.middle.append(
                {
                    n: (sum(p[0] for p in at) / len(at), sum(p[1] for p in at) / len(at))
                    for n, at in nets.items()
                }
            )


def corner_holes(width: float, height: float) -> list[BoardHole]:
    low, right, bottom = _CORNER, width - _CORNER, height - _CORNER
    return [BoardHole(x=x, y=y) for y in (low, bottom) for x in (low, right)]


def suggested_size(board: Board, holes: bool) -> tuple[float, float]:
    """A first guess for the board, in mm."""
    area, side, short = 0.0, 0.0, 0.0
    edge = 0.0
    for part in board.parts:
        shape = shape_of(part)
        if len(shape.courtyards) > 1:  # other parts can stand between its headers
            area += sum((b[2] - b[0] + 4) * (b[3] - b[1]) for b in shape.courtyards)
            box = (
                min(b[0] for b in shape.courtyards), min(b[1] for b in shape.courtyards),
                max(b[2] for b in shape.courtyards), max(b[3] for b in shape.courtyards),
            )  # fmt: skip
        else:
            box = shape.courtyards[0]
            area += (box[2] - box[0] + 2.5) * (box[3] - box[1] + 2.5)
        w, h = sorted((box[2] - box[0], box[3] - box[1]))
        short, side = max(short, w), max(side, h)
        if shape.leaves_board:
            edge += box[2] - box[0] + 1
    area = 1.35 * area + (4 * 81 if holes else 0)
    height = max(math.sqrt(area / 1.3), short + 2, 15)
    width = max(area / height, side + 2, 20)
    if 2 * (width + height) < 1.6 * edge:
        width = max(width, 1.6 * edge / 2 - height)
    return tuple(min(MAX_SIDE, 5 * math.ceil(v / 5 - 1e-6)) for v in (width, height))  # type: ignore[return-value]


class _Table:
    def __init__(self, board: Board, only: Collection[str] | None) -> None:
        self.board = board
        nets = nets_of(board.circuit)
        self.names = [n.name for n in board.circuit.nets]
        number = {name: n for n, name in enumerate(self.names)}
        self.weight = [0.2 if n.kind == "ground" else 1.0 for n in board.circuit.nets]
        self.holes = [hole_box(h) for h in board.holes]
        self.items: list[_Item] = []
        for part in board.parts:
            shape = shape_of(part)
            side = (0, 1) if shape.leaves_board else _USB_END.get(shape.id)
            self.items.append(
                _Item(
                    part=part,
                    free=only is None or part.ref in only,
                    boxes=[
                        [turned_box(c, r) for c in shape.courtyards + shape.keep_clear]
                        for r in (0, 90, 180, 270)
                    ],
                    inside=len(shape.courtyards),
                    pads=[
                        [
                            (number[net], *turned(p.x, p.y, r))
                            for p in shape.pads
                            if p.pin and (net := nets.get((part.ref, p.pin)))
                        ]
                        for r in (0, 90, 180, 270)
                    ],
                    front=None if side is None else [_unit(turned(*side, r)) for r in (0, 90, 180, 270)],
                    pull=4.0 if shape.leaves_board else 0.7,
                )
            )
        self.on: list[list[int]] = [[] for _ in self.names]  # net -> items
        for n, item in enumerate(self.items):
            for net in {p[0] for p in item.pads[0]}:
                self.on[net].append(n)
        self.near = self._decoupling()

    def _decoupling(self) -> dict[int, tuple[int, int]]:
        """Capacitor -> (chip, supply net). Capacitors on one net are shared out over its chips."""
        kinds = {n.name: n.kind for n in self.board.circuit.nets}
        used: dict[int, int] = {}
        out = {}
        for n, item in enumerate(self.items):
            if not item.part.component_id.startswith("capacitor"):
                continue
            nets = {p[0] for p in item.pads[0]}
            supply = [x for x in nets if kinds[self.names[x]] != "ground"]
            if len(nets) != 2 or len(supply) != 1:
                continue
            chips = [
                m for m in self.on[supply[0]]
                if get_part(self.items[m].part.component_id).category in _CHIPS
                and self.items[m].front is None or self.items[m].part.footprint in _USB_END
            ]  # fmt: skip
            chips = [m for m in chips if m != n and m in self.on[supply[0]]]
            if chips:
                chip = min(chips, key=lambda m: used.get(m, 0))
                used[chip] = used.get(chip, 0) + 1
                out[n] = (chip, supply[0])
        return out

    def cost(self, touched: set[int]) -> float:
        """Everything that depends on these items."""
        total = 0.0
        items, width, height = self.items, self.board.width, self.board.height
        for net in {net for n in touched for net in items[n].middle[0]}:
            if len(self.on[net]) < 2:
                continue
            x0 = y0 = math.inf
            x1 = y1 = -math.inf
            for n in self.on[net]:
                part = items[n].part
                x, y = items[n].middle[part.rotation // 90][net]
                x, y = part.x + x, part.y + y
                x0, x1, y0, y1 = min(x0, x), max(x1, x), min(y0, y), max(y1, y)
            total += self.weight[net] * (x1 - x0 + y1 - y0)
        done: set[int] = set()
        for n in touched:
            item, part = items[n], items[n].part
            mine = [_at(b, part) for b in item.boxes[part.rotation // 90]]
            for m, other in enumerate(items):
                if m == n or m in done:
                    continue
                theirs = other.part
                for b in other.boxes[theirs.rotation // 90]:
                    bx0, by0, bx1, by1 = b[0] + theirs.x, b[1] + theirs.y, b[2] + theirs.x, b[3] + theirs.y
                    for ax0, ay0, ax1, ay1 in mine:
                        dx, dy = min(ax1 - bx0, bx1 - ax0), min(ay1 - by0, by1 - ay0)
                        d = min(dx, dy)
                        if d > -_SPACE:
                            total += 15 + 25 * (d + _SPACE) if d > 0.01 else 6 * (d + _SPACE)
            for a in mine:
                total += sum(15 + 25 * overlap(a, h) for h in self.holes if overlap(a, h) > 0.01)
            for a in mine[: item.inside]:
                out = max(0, -a[0]) + max(0, -a[1]) + max(0, a[2] - width) + max(0, a[3] - height)
                total += 15 + 30 * out if out > 0.3 else 0
            if item.front:
                dx, dy = item.front[part.rotation // 90]
                box = mine[0]
                gap = (
                    (width - box[2] if dx > 0 else box[0]) if dx else (height - box[3] if dy > 0 else box[1])
                )
                total += item.pull * abs(gap)
            done.add(n)
        for cap, (chip, net) in self.near.items():
            if cap in touched or chip in touched:
                total += 2.5 * self._distance(cap, chip, net)
        return total

    def _distance(self, a: int, b: int, net: int) -> float:
        def ends(n: int) -> list[tuple[float, float]]:
            part = self.items[n].part
            return [
                (part.x + x, part.y + y) for k, x, y in self.items[n].pads[part.rotation // 90] if k == net
            ]

        return min(math.dist(p, q) for p in ends(a) for q in ends(b))


def _unit(v: tuple[float, float]) -> tuple[int, int]:
    return round(v[0]), round(v[1])


def _at(b: Box, p: BoardPart) -> Box:
    return b[0] + p.x, b[1] + p.y, b[2] + p.x, b[3] + p.y


def _snap(v: float) -> float:
    return round(round(v / GRID) * GRID, 4)


def _to_edge(item: _Item, board: Board, dice: random.Random) -> None:
    """Put a connector somewhere at an edge, facing out."""
    part = item.part
    part.rotation = dice.choice((0, 90, 180, 270))
    box = item.boxes[part.rotation // 90][0]
    assert item.front is not None
    dx, dy = item.front[part.rotation // 90]
    along_x = dice.uniform(-box[0], max(-box[0], board.width - box[2]))
    along_y = dice.uniform(-box[1], max(-box[1], board.height - box[3]))
    x = (board.width - box[2] if dx > 0 else -box[0]) if dx else along_x
    y = (board.height - box[3] if dy > 0 else -box[1]) if dy else along_y
    # Rounded inwards, so that nothing sticks out.
    part.x = round((math.floor if dx > 0 else math.ceil)(x / GRID - 1e-9) * GRID, 4) if dx else _snap(x)
    part.y = round((math.floor if dy > 0 else math.ceil)(y / GRID - 1e-9) * GRID, 4) if dy else _snap(y)


def place(
    board: Board,
    *,
    only: Collection[str] | None = None,
    tries: int = 2,
    check: Callable[[], None] = lambda: None,
) -> bool:
    """Place all parts, or only some around the others. Returns whether nothing collides."""
    table = _Table(board, only)
    free = [n for n, item in enumerate(table.items) if item.free]
    if not free:
        return not placement_problems(board)
    best = min((_anneal(table, board, free, seed, check) for seed in range(1, tries + 1)), key=lambda r: r[0])
    for item, (x, y, rotation) in zip(table.items, best[1], strict=True):
        item.part.x, item.part.y, item.part.rotation = x, y, rotation
    return not placement_problems(board)


def _anneal(
    table: _Table, board: Board, free: list[int], seed: int, check: Callable[[], None]
) -> tuple[float, list[tuple[float, float, Rotation]]]:
    dice = random.Random(seed)
    for n in free:
        item = table.items[n]
        if item.front:
            _to_edge(item, board, dice)
        else:
            item.part.x, item.part.y = (
                _snap(dice.uniform(0, board.width)),
                _snap(dice.uniform(0, board.height)),
            )
            item.part.rotation = dice.choice((0, 90, 180, 270))
    rounds = min(45_000, 2500 * len(free) + 4000)
    hot, cold = 40.0, 0.15
    everyone = set(range(len(table.items)))
    now = table.cost(everyone)
    best = now
    saved: list[tuple[float, float, Rotation]] = [(i.part.x, i.part.y, i.part.rotation) for i in table.items]
    for step in range(rounds):
        if step % 250 == 0:
            check()
        heat = hot * (cold / hot) ** (step / rounds)
        reach = max(2 * GRID, 0.5 * max(board.width, board.height) * (1 - step / rounds) ** 2)
        n = dice.choice(free)
        item = table.items[n]
        part = item.part
        touched = {n}
        was: list[tuple[BoardPart, float, float, Rotation]] = [(part, part.x, part.y, part.rotation)]
        kind = dice.random()
        if kind < 0.12 and len(free) > 1:
            other = table.items[m := dice.choice(free)]
            if m == n or (other.front is None) != (item.front is None):
                continue
            touched.add(m)
            was.append((other.part, other.part.x, other.part.y, other.part.rotation))
        before = table.cost(touched)
        if len(touched) == 2:
            o = was[1][0]
            (part.x, part.y), (o.x, o.y) = (o.x, o.y), (part.x, part.y)
        elif item.front and item.pull > 1 and kind < 0.3:
            _to_edge(item, board, dice)
        elif kind < 0.3:
            part.rotation = dice.choice((0, 90, 180, 270))
        else:
            part.x = _snap(part.x + dice.uniform(-reach, reach))
            part.y = _snap(part.y + dice.uniform(-reach, reach))
        change = table.cost(touched) - before
        if change <= 0 or dice.random() < math.exp(-change / heat):
            now += change
            if now < best - 1e-6:
                best = now
                saved = [(i.part.x, i.part.y, i.part.rotation) for i in table.items]
        else:
            for p, x, y, rotation in was:
                p.x, p.y, p.rotation = x, y, rotation
    return best, saved


def place_and_size(board: Board, holes: bool, check: Callable[[], None] = lambda: None) -> bool:
    """Find a board size on which everything fits, and place all parts. False if even the largest is too
    small."""
    width, height = suggested_size(board, holes)
    margin = 0 if RULES[board.rules].edge < 0.8 else 1
    for _ in range(10):
        board.width, board.height = width + margin, height + margin
        board.holes = corner_holes(board.width, board.height) if holes else []
        if place(board, check=check):
            return True
        if width >= MAX_SIDE and height >= MAX_SIDE:
            return False
        width, height = min(MAX_SIDE, width + 5), min(MAX_SIDE, height + 5)
    return False
