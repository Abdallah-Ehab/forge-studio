"""Finds places on a breadboard for the parts of a circuit, and the wires that are still needed.

Parts go on one by one, each to the place that needs the fewest and shortest wires: legs that belong together
share a strip. Then every part gets a second chance, and the best of a few orders wins.
"""

import math
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field

from forge_core.schemas import Circuit
from forge_parts.footprints import Box

from forge_electronics.board import nets_of
from forge_electronics.breadboard import (
    BOARD_STEP,
    COLUMNS,
    RAIL_Y,
    RAILS,
    BoardSize,
    Hole,
    PartBeside,
    RailNets,
    Seat,
    Shape,
    Strip,
    holes_of,
    position,
    rail_columns,
    rail_nets,
    shape_for,
    strip_of,
)

WIRE = 10.0  # what a wire costs, in steps of 2.54 mm of its length
LENGTH = 0.6
RIGHT = 0.3  # for every column that a part is further to the right
_CLEARER = 20.0  # how much better a larger board must be
FIRST = 4  # column from which parts go on
_SIZES: tuple[tuple[BoardSize, int], ...] = (("half", 1), ("full", 1), ("full", 2))


_SMALL = ("resistor", "diode", "disc", "can", "led", "thermistor", "photocell", "buzzer", "tilt")


class NoRoom(Exception):
    """This many boards of this size aren't enough."""


@dataclass
class Joint:
    """A wire between two ends. An end is a hole, or a (ref, pin) beside the board."""

    net: str
    a: Hole | tuple[str, str]
    b: Hole | tuple[str, str]


@dataclass
class Layout:
    size: BoardSize
    boards: int
    seats: dict[str, Seat]
    shapes: dict[str, Shape]
    beside: list[PartBeside]
    rails: RailNets
    wires: list[Joint] = field(default_factory=list)


def _inside(box: Box, x: float, y: float) -> bool:
    return box[0] + 0.1 < x < box[2] - 0.1 and box[1] + 0.1 < y < box[3] - 0.1


def _overlap(one: Box, two: Box) -> bool:
    return (
        min(one[2], two[2]) - max(one[0], two[0]) > 0.05 and min(one[3], two[3]) - max(one[1], two[1]) > 0.05
    )


class _Grid:
    """The holes of the empty boards, and what can be worked out once for all tries."""

    def __init__(self, size: BoardSize, boards: int) -> None:
        self.size: BoardSize = size
        self.boards = boards
        rows = [(row, range(1, COLUMNS[size] + 1)) for row in "abcdefghij"]
        rows += [(row, rail_columns(size)) for row in RAILS]
        holes = [Hole(b, row, c) for b in range(1, boards + 1) for row, columns in rows for c in columns]
        self.where = {hole: position(hole, size) for hole in holes}
        self.strip = {hole: strip_of(hole, size) for hole in holes}
        self.middle = {
            s: position(Hole(s.board, "c" if s.half == "a" else "h", s.number), size)
            for s in self.strip.values()
            if s.half not in RAILS
        }
        self.by_place: dict[tuple[int, int], list[Hole]] = {}
        for hole, (x, y) in self.where.items():
            self.by_place.setdefault((int(x), math.floor(y)), []).append(hole)
        self.hidden: dict[int, list[Hole]] = {}
        self.bit = {hole: 1 << n for n, hole in enumerate(holes)}
        self.masks: dict[int, tuple[int, int]] = {}
        self.seats: dict[tuple[str, str], list[tuple[float, int, Seat]]] = {}

    def count(self, hole: Hole) -> int:
        """The column, counted on over all boards."""
        return (hole.board - 1) * COLUMNS[self.size] + hole.column

    def places(self, shape: Shape) -> list[tuple[float, int, Seat]]:
        """Where a part could go on an empty board: how good that place is by itself, its last column, and the
        place, the best one first."""
        kind = shape.item.component_id, shape.footprint.id if shape.footprint else ""
        if kind not in self.seats:
            found = []
            for seat in shape.seats(self.size, self.boards, COLUMNS[self.size] * self.boards):
                columns = [self.count(h) for _, _, h in seat.legs]
                score = seat.odd + RIGHT * max(columns)
                if shape.form not in ("module", "chip"):  # the first columns are for the wires of the supply
                    score += 4 * max(0, FIRST - min(h.column for _, _, h in seat.legs))
                found.append((score, max(columns), seat))
            self.seats[kind] = sorted(found, key=lambda x: x[0])
        return self.seats[kind]

    def mask(self, seat: Seat) -> tuple[int, int]:
        """The holes of the legs and the hidden holes, one bit for each hole."""
        if id(seat) not in self.masks:
            legs = sum(self.bit[hole] for _, _, hole in seat.legs)
            self.masks[id(seat)] = legs, sum(self.bit[hole] for hole in self.under(seat))
        return self.masks[id(seat)]

    def under(self, seat: Seat) -> list[Hole]:
        """The holes that the part or its bare legs hide. Those of its own legs don't count."""
        if id(seat) not in self.hidden:
            own = {hole for _, _, hole in seat.legs}
            x0, y0, x1, y1 = seat.room
            self.hidden[id(seat)] = [
                hole
                for x in range(math.floor(x0), math.ceil(x1) + 1)
                for y in range(math.floor(y0), math.ceil(y1) + 1)
                for hole in self.by_place.get((x, y), ())
                if hole not in own and _inside(seat.room, *self.where[hole])
            ]
        return self.hidden[id(seat)]


class _Table:
    """The boards with what is on them so far."""

    def __init__(self, circuit: Circuit, grid: _Grid, rails: RailNets) -> None:
        self.grid, self.boards, self.rails = grid, grid.boards, rails
        self.size: BoardSize = grid.size
        self.where, self.under = grid.where, grid.under
        self.net_of = nets_of(circuit)
        self.pins = {n.name: [(p.ref, p.pin) for p in n.pins] for n in circuit.nets}
        self.seats: dict[str, Seat] = {}
        self.legs: dict[Hole, tuple[str, str | None]] = {}
        self.covered: dict[Hole, int] = {}
        self.used = self.hidden = 0  # the same as bits, because most places fail on them
        self.strips: dict[Strip, tuple[str, int]] = {}  # what is on a strip, and how many legs
        self.ends: dict[str, list[tuple[str, str, Hole]]] = {n: [] for n in self.pins}

    def key(self, ref: str, pin: str | None, pad: str) -> str:
        """The net of a leg, or a name of its own for one that isn't connected."""
        return self.net_of.get((ref, pin or "")) or f"?{ref}.{pin or pad}"

    def put(self, ref: str, seat: Seat) -> None:
        self.seats[ref] = seat
        used, hidden = self.grid.mask(seat)
        self.used |= used
        self.hidden |= hidden
        for pad, pin, hole in seat.legs:
            self.legs[hole] = (ref, pin)
            key, strip = self.key(ref, pin, pad), self.grid.strip[hole]
            self.strips[strip] = (key, self.strips.get(strip, (key, 0))[1] + 1)
            if key in self.ends:
                self.ends[key].append((ref, pin or "", hole))
        for hole in self.under(seat):
            self.covered[hole] = self.covered.get(hole, 0) + 1

    def take(self, ref: str) -> Seat:
        seat = self.seats.pop(ref)
        used, hidden = self.grid.mask(seat)  # bodies never hide the same hole
        self.used &= ~used
        self.hidden &= ~hidden
        for pad, pin, hole in seat.legs:
            del self.legs[hole]
            strip = self.grid.strip[hole]
            key, count = self.strips.pop(strip)
            if count > 1:
                self.strips[strip] = (key, count - 1)
            if (net := self.key(ref, pin, pad)) in self.ends:
                self.ends[net].remove((ref, pin or "", hole))
        for hole in self.under(seat):
            self.covered[hole] -= 1
        return seat

    def fits(self, ref: str, seat: Seat) -> bool:
        used, hides = self.grid.mask(seat)
        if used & (self.used | self.hidden) or hides & (self.used | self.hidden):
            return False
        mine: dict[Strip, str] = {}
        for pad, pin, hole in seat.legs:
            strip, key = self.grid.strip[hole], self.key(ref, pin, pad)
            if strip.half in RAILS and key != (
                self.rails.minus if strip.half[0] == "-" else self.rails.plus
            ):  # fmt: skip
                return False
            if self.strips.get(strip, (key,))[0] != key or mine.setdefault(strip, key) != key:
                return False
        left, right = seat.room[0] - 3, (seat.label or seat.room)[2]
        for other in self.seats.values():  # a name takes less than three columns
            if other.room[2] <= left or other.room[0] >= right:
                continue
            if _overlap(seat.room, other.room) or (
                seat.label
                and _overlap(seat.label, other.room)
                or other.label
                and _overlap(other.label, seat.room)
            ):
                return False
        hidden = self.under(seat)
        gone = {hole for _, _, hole in seat.legs}.union(hidden)
        touched = {*mine, *(self.grid.strip[h] for h in hidden)}
        full = [s for s in touched if s.half not in RAILS and all(h in gone for h in self.free(s))]
        if not full:
            return True
        self.put(ref, seat)
        ok = all(self._reachable(strip) for strip in full)
        self.take(ref)
        return ok

    def free(self, strip: Strip) -> list[Hole]:
        return [h for h in holes_of(strip, self.size) if h not in self.legs and not self.covered.get(h)]

    def _reachable(self, strip: Strip) -> bool:
        """Whether a strip still has a hole for a wire, if its net goes on somewhere else."""
        if strip not in self.strips or strip.half in RAILS:
            return True
        net = self.strips[strip][0]
        if net not in self.pins or self.free(strip):
            return True
        group = next(g for g in self.groups(net) if strip in g)
        here = {(ref, pin) for ref, pin, hole in self.ends[net] if self.grid.strip[hole] in group}
        others = len(self.pins[net]) - len(here)
        if net in (self.rails.minus, self.rails.plus):
            others = 1
        return others == 0 or any(self.free(s) for s in group)

    def groups(self, net: str) -> list[set[Strip]]:
        """Strips of a net that are connected without a wire, because a part joins them: the two GND pins of
        a module, or the two legs on each side of a button."""
        out: list[tuple[set[Strip], set[tuple[str, str]]]] = []
        for ref, pin, hole in self.ends[net]:
            strips, pins = {self.grid.strip[hole]}, {(ref, pin)}
            rest = []
            for s, p in out:
                if s & strips or p & pins:
                    strips, pins = strips | s, pins | p
                else:
                    rest.append((s, p))
            out = [*rest, (strips, pins)]
        return [s for s, _ in out]

    def cost(self, net: str) -> float:
        """What the wires of a net cost, about."""
        if net not in self.pins:
            return 0.0
        groups = self.groups(net)
        middle = [[self.grid.middle[s] for s in g if s.half not in RAILS] for g in groups]
        if net in (self.rails.minus, self.rails.plus):
            sign = "-" if net == self.rails.minus else "+"
            loose = [m for g, m in zip(groups, middle, strict=True) if not any(s.half in RAILS for s in g)]
            return sum(WIRE + LENGTH * min(y % BOARD_STEP - RAIL_Y[f"{sign}a"] for _, y in m) for m in loose)
        total, left = 0.0, middle[1:]
        joined = middle[:1]
        while left:
            best = min(
                (min(math.dist(p, q) for m in joined for p in m for q in g), n) for n, g in enumerate(left)
            )
            total += WIRE + LENGTH * best[0]
            joined.append(left.pop(best[1]))
        return total

    def _more(self, ref: str, seat: Seat) -> float:
        """What the wires for the legs of a small part cost, on top of those that are needed already."""
        total = 0.0
        for pad, pin, hole in seat.legs:
            strip, net = self.grid.strip[hole], self.key(ref, pin, pad)
            if strip.half in RAILS or strip in self.strips or net not in self.pins:
                continue
            x, y = self.grid.middle[strip]
            if net in (self.rails.minus, self.rails.plus):
                total += WIRE + LENGTH * (y % BOARD_STEP - RAIL_Y["-a" if net == self.rails.minus else "+a"])
            elif self.ends[net]:
                others = (self.grid.middle[self.grid.strip[h]] for _, _, h in self.ends[net])
                total += WIRE + LENGTH * min(math.dist((x, y), other) for other in others)
        return total

    def best_seat(self, ref: str, shape: Shape, check: Callable[[], None]) -> Seat | None:
        found = self.good_seats(ref, shape, check, 1)
        return found[0][1] if found else None

    def good_seats(
        self, ref: str, shape: Shape, check: Callable[[], None], most: int
    ) -> list[tuple[float, Seat]]:
        """The best places for a part, with their costs."""
        check()
        last = max((self.grid.count(h) for h in self.legs), default=0)
        everywhere = COLUMNS[self.size] * self.boards
        nets = {self.key(ref, p.id, p.id) for p in shape.item.pins}
        # Two legs more never make the wires of a net cheaper. Only a pin with several legs can do that.
        small = shape.form in _SMALL
        least = sum(self.cost(n) for n in nets) if small else 0.0
        best: list[tuple[float, Seat]] = []
        found: dict[tuple[bool, frozenset[Strip]], tuple[float, Seat]] = {}
        for limit in (last + 12, everywhere):
            for score, column, seat in self.grid.places(shape):
                if len(best) == most and score + least >= best[-1][0]:
                    break
                if column > limit:
                    continue
                if small:  # the wires for its legs are easy to count, and most places need too many
                    score += least + self._more(ref, seat)
                    if len(best) == most and score >= best[-1][0] or not self.fits(ref, seat):
                        continue
                else:
                    if not self.fits(ref, seat):
                        continue
                    self.put(ref, seat)
                    score += sum(self.cost(n) for n in nets)
                    self.take(ref)
                # One place for each set of strips, and one more in the outer row, which leaves room for
                # another part in the same strips.
                outer = seat.legs[0][2].row in "aj"
                strips = outer, frozenset(self.grid.strip[h] for _, _, h in seat.legs)
                if strips in found and score >= found[strips][0] - 1e-9:
                    continue
                found[strips] = score, seat
                best = sorted(found.values(), key=lambda x: x[0])[:most]
            if best or limit >= everywhere:
                break
        return best


# --- Wires ----------------------------------------------------------------------------------------


class _Wiring:
    def __init__(self, table: _Table, beside: list[str], sources: set[str]) -> None:
        self.t, self.beside, self.sources = table, set(beside), sources
        self.wires: list[Joint] = []
        self.taken: set[Hole] = set()

    def free(self, strips: set[Strip]) -> list[Hole]:
        return [h for s in sorted(strips) for h in self.t.free(s) if h not in self.taken]

    def _nearest(self, one: list[Hole], two: list[Hole]) -> tuple[Hole, Hole]:
        """The two closest holes. Straight wires along a column look better than slanted ones."""

        def away(a: Hole, b: Hole) -> tuple[float, Hole, Hole]:
            (ax, ay), (bx, by) = self.t.where[a], self.t.where[b]
            return abs(ax - bx) * 1.3 + abs(ay - by), a, b

        if not one or not two:
            raise NoRoom
        _, a, b = min(away(a, b) for a in one for b in two)
        return a, b

    def join(self, net: str, a: Hole | tuple[str, str], b: Hole | tuple[str, str]) -> None:
        self.wires.append(Joint(net, a, b))
        self.taken |= {end for end in (a, b) if isinstance(end, Hole)}

    def _empty_strip(self, near: list[Hole], keep: int = 5) -> Strip:
        """An unused strip next to these holes."""
        used = {self.t.grid.strip[h] for h in self.taken} | self.t.strips.keys()
        found = [
            Strip(b, half, c)
            for b in range(1, self.t.boards + 1)
            for half in "aj"
            for c in range(1, COLUMNS[self.t.size] + 1)
        ]
        x, y = (
            self.t.where[near[0]] if near else (max((s.number for s in used if s.half in "aj"), default=0), 0)
        )
        free = [s for s in found if s not in used and len(self.free({s})) >= keep]
        if not free:
            raise NoRoom
        return min(free, key=lambda s: math.dist(self.t.grid.middle[s], (x + 1, y)))

    def signal(self, net: str) -> None:
        groups = self.t.groups(net)
        outside = [(r, p) for r, p in self.t.pins[net] if r in self.beside]
        if not groups:
            if len(outside) < 2:
                return
            if len(outside) == 2:
                self.join(net, *outside)
                return
            groups = [{self._empty_strip([])}]
        joined, left = groups[0], groups[1:]
        todo = len(left) + len(outside)

        def room() -> None:
            """If this wire takes the last hole of the net while more must follow, go on in a new strip."""
            nonlocal joined
            free = self.free(joined)
            if todo > 1 and len(free) + sum(len(self.free(g)) - 2 for g in left) < 2 and len(free) < 2:
                new = self._empty_strip(free)
                a, b = self._nearest(free, self.free({new}))
                self.join(net, a, b)
                joined = joined | {new}

        while left:
            room()
            mine = self.free(joined)
            options = [(self._nearest(mine, self.free(g)), n) for n, g in enumerate(left)]
            (a, b), n = min(options, key=lambda o: math.dist(self.t.where[o[0][0]], self.t.where[o[0][1]]))
            self.join(net, a, b)
            joined = joined | left.pop(n)
            todo -= 1
        for end in outside:
            room()
            free = self.free(joined)
            if not free:
                raise NoRoom
            # From above or below, whichever side the strip is on: the outer holes are the easiest to reach.
            self.join(net, end, min(free, key=lambda h: (-abs(self.t.where[h][1] % BOARD_STEP - 5.5), h)))
            todo -= 1

    def supply(self, net: str, sign: str) -> None:
        """A net on a rail. The rails beside row a are the main ones; the others help if that saves length."""
        t = self.t
        groups = t.groups(net)
        direct = {s for g in groups for s in g if s.half in RAILS}
        loose = [g for g in groups if not any(s.half in RAILS for s in g)]
        outside = [(r, p) for r, p in t.pins[net] if r in self.beside]
        both = [h for h in t.where if h.is_rail and h.row[0] == sign]
        main = [h for h in both if h.row[1] == "a"]
        best: tuple[float, list[Joint]] | None = None
        before = len(self.wires), set(self.taken)
        for allowed in (main, both):
            self.wires, self.taken = self.wires[: before[0]], set(before[1])
            try:
                self._supply(net, sign, allowed, loose, direct, outside)
            except NoRoom:
                continue
            made = self.wires[before[0] :]
            cost = sum(WIRE + LENGTH * self._length(w) for w in made)
            cost += 6 * any(isinstance(h, Hole) and h.row[1:] == "j" for w in made for h in (w.a, w.b))
            if best is None or cost < best[0]:
                best = cost, made
        self.wires, self.taken = self.wires[: before[0]], set(before[1])
        if best is None:
            raise NoRoom
        for w in best[1]:
            self.join(w.net, w.a, w.b)

    def _length(self, w: Joint) -> float:
        if isinstance(w.a, Hole) and isinstance(w.b, Hole):
            return math.dist(self.t.where[w.a], self.t.where[w.b])
        return 0.0

    def _supply(
        self, net: str, sign: str, allowed: list[Hole], loose: list[set[Strip]], direct: set[Strip],
        outside: list[tuple[str, str]],
    ) -> None:  # fmt: skip
        t = self.t
        used = set(direct)

        def open_holes(holes: list[Hole]) -> list[Hole]:
            return [h for h in holes if h not in t.legs and not t.covered.get(h) and h not in self.taken]

        for group in sorted(loose, key=lambda g: min(g)):
            a, b = self._nearest(self.free(group), open_holes(allowed))
            self.join(net, a, b)
            used.add(t.grid.strip[b])
        if not used:
            used.add(Strip(1, f"{sign}a", 0))
        # Rails that are used in several places are joined at their ends.
        done, rest = [min(used)], sorted(used - {min(used)})
        while rest:
            pairs = [(self._bridge(open_holes, a, b), b) for a in done for b in rest]
            (_, a, b), strip = min(pairs, key=lambda p: p[0][0])
            self.join(net, a, b)
            rest.remove(strip)
            done.append(strip)
        last = max((h.column for h in t.legs if h.board == 1), default=1) + 2
        for end in outside:
            free = open_holes([h for s in done for h in holes_of(s, t.size)])
            if not free:
                raise NoRoom
            # Supplies and boards come from the left. The wires of motors go on where the last part is.
            aim = 1 if end[0] in self.sources else last
            self.join(net, end, min(free, key=lambda h: (h.board, h.row[1] == "j", abs(h.column - aim))))

    def _bridge(
        self, open_holes: Callable[[list[Hole]], list[Hole]], a: Strip, b: Strip
    ) -> tuple[float, Hole, Hole]:
        one, two = (open_holes(holes_of(s, self.t.size)) for s in (a, b))
        if not one or not two:
            raise NoRoom
        if a.board == b.board and a.half != b.half and a.number == b.number:
            # From side to side at the right end, where it is out of the way.
            pair = max(one, key=lambda h: h.column), max(two, key=lambda h: h.column)
        else:
            pair = self._nearest(one, two)
        return math.dist(self.t.where[pair[0]], self.t.where[pair[1]]), *pair


def _wire_up(table: _Table, beside: list[PartBeside]) -> list[Joint]:
    work = _Wiring(table, [b.ref for b in beside], {b.ref for b in beside if b.brings_power})
    rails = table.rails
    for net, sign in ((rails.minus, "-"), (rails.plus, "+")):
        if net:
            work.supply(net, sign)
    others = [n for n in table.pins if n not in (rails.minus, rails.plus) and len(table.pins[n]) > 1]
    for net in sorted(others, key=lambda n: -len(table.groups(n))):
        work.signal(net)
    return work.wires


# --- The search -----------------------------------------------------------------------------------


def _orders(circuit: Circuit, shapes: dict[str, Shape], rails: RailNets) -> Iterator[list[str]]:
    """Chips and modules first, then in different orders. Most are along the wires, like reading a circuit."""
    big = [r for r in shapes if shapes[r].form in ("module", "chip", "row_module", "upright")]
    category = {c.ref: c.category for c in circuit.components}
    big.sort(key=lambda r: (shapes[r].form in ("row_module", "upright"), category[r] != "mcu"))
    small = [r for r in shapes if r not in big]
    links: dict[str, set[str]] = {r: set() for r in category}
    for net in circuit.nets:
        if net.name not in (rails.minus, rails.plus):
            refs = {p.ref for p in net.pins}
            for r in refs:
                links[r] |= refs - {r}

    def along(start: list[str], rest: list[str]) -> list[str]:
        done, rest = [*start], [*rest]
        while rest:
            near = max(rest, key=lambda r: (len(links[r] & set(done[-3:])), len(links[r] & set(done))))
            rest.remove(near)
            done.append(near)
        return done

    outside = [r for r in category if r not in shapes]
    yield [r for r in along([*outside, *big], small) if r in shapes]
    yield [*big, *small]
    yield [r for r in along([*outside, *big], small[::-1]) if r in shapes]
    wide = [r for r in small if len(shapes[r].item.pins) > 2]
    yield [
        *big,
        *wide,
        *(r for r in along([*big, *wide], [r for r in small if r not in wide]) if r not in wide),
    ]


def _out_of_order(table: _Table, shapes: dict[str, Shape]) -> int:
    """Pairs of similar parts, such as R1 and R2, with the later one further left."""
    at = [(shapes[r].form, min(table.grid.count(h) for _, _, h in table.seats[r].legs)) for r in shapes]
    return sum(a[0] == b[0] and a[1] > b[1] for n, a in enumerate(at) for b in at[n + 1 :])


def _against_flow(circuit: Circuit, table: _Table, rails: RailNets) -> int:
    """Wires of the circuit that lead back to the left: from a part near the supply to one further on."""
    far = {p.ref: 0 for n in circuit.nets if n.name == rails.plus for p in n.pins}
    signals = [n for n in circuit.nets if n.name not in (rails.plus, rails.minus)]
    for step in range(len(circuit.components)):
        for net in signals:
            if any(far.get(p.ref) == step for p in net.pins):
                for p in net.pins:
                    far.setdefault(p.ref, step + 1)
    column = {r: min(table.grid.count(h) for _, _, h in seat.legs) for r, seat in table.seats.items()}
    back = 0
    for net in signals:
        refs = [p.ref for p in net.pins if p.ref in column and p.ref in far]
        back += sum(far[a] < far[b] and column[a] > column[b] for a in refs for b in refs)
    return back


def _score(table: _Table, wires: list[Joint]) -> float:
    right = max((table.grid.count(h) for h in table.legs), default=0)
    ends = [(w.a, w.b) for w in wires if isinstance(w.a, Hole) and isinstance(w.b, Hole)]
    length = sum(math.dist(table.where[a], table.where[b]) for a, b in ends)
    odd = sum(s.odd for s in table.seats.values())
    return WIRE * len(wires) + LENGTH * length + RIGHT * right + odd


def _mates(circuit: Circuit, shapes: dict[str, Shape]) -> dict[str, list[str]]:
    """Small parts that only have each other on a net, such as an LED and its resistor. They belong in one
    strip, so they get their places together."""
    out: dict[str, list[str]] = {}
    for net in circuit.nets:
        refs = [p.ref for p in net.pins if p.ref in shapes and shapes[p.ref].form in _SMALL]
        if len(net.pins) == 2 and len(set(refs)) == 2:
            for one, two in (refs, refs[::-1]):
                out.setdefault(one, []).append(two)
    return out


def _settle(
    table: _Table, shapes: dict[str, Shape], ref: str, mate: str | None, check: Callable[[], None]
) -> bool:
    """Put a part on the board, and its mate too if there is one. False if there is no room."""
    if mate is None:
        seat = table.best_seat(ref, shapes[ref], check)
        if seat:
            table.put(ref, seat)
        return seat is not None
    best: tuple[float, Seat, Seat] | None = None
    for tries in (14, 60):
        for cost, seat in table.good_seats(ref, shapes[ref], check, tries):
            table.put(ref, seat)
            for more, other in table.good_seats(mate, shapes[mate], check, 1):
                if best is None or cost + more < best[0] - 1e-9:
                    best = cost + more, seat, other
            table.take(ref)
        if best:
            strips = [{table.grid.strip[h] for _, _, h in seat.legs} for seat in best[1:]]
            if strips[0] & strips[1]:
                break  # they share a strip, as they should
    if best:
        table.put(ref, best[1])
        table.put(mate, best[2])
    return best is not None


def lay_out(
    circuit: Circuit, size: BoardSize | None = None, check: Callable[[], None] = lambda: None
) -> Layout:
    """Places for all parts and all wires. Raises NoRoom if they don't fit on two large boards, or on the
    size that was asked for."""
    beside: list[PartBeside] = []
    shapes: dict[str, Shape] = {}
    for item in circuit.components:
        found = shape_for(item)
        if isinstance(found, PartBeside):
            beside.append(found)
        else:
            shapes[item.ref] = found
    rails = rail_nets(circuit, shapes)
    chosen: _Try | None = None
    for board, count in _SIZES:
        if size and board != size:
            continue
        best = _best(circuit, _Grid(board, count), shapes, beside, rails, check)
        # Room is cheap. If the parts only fit by standing in odd ways, the next larger board is clearer.
        if best and (chosen is None or best.score + _CLEARER < chosen.score):
            chosen = best
        if chosen and (chosen.board != board or not chosen.crowded):
            break
    if chosen is None:
        raise NoRoom
    pins = {(p.ref, p.pin) for n in circuit.nets if len(n.pins) > 1 for p in n.pins}
    for b in beside:
        item = next(c for c in circuit.components if c.ref == b.ref)
        b.pins = [p.id for p in item.pins if (b.ref, p.id) in pins]
    table = chosen.table
    ends = [h for w in chosen.wires for h in (w.a, w.b) if isinstance(h, Hole)]
    boards = max((h.board for h in (*table.legs, *ends)), default=1)
    seats = {ref: table.seats[ref] for ref in shapes}
    return Layout(table.size, boards, seats, shapes, beside, rails, chosen.wires)


@dataclass
class _Try:
    score: float
    table: _Table
    wires: list[Joint]

    @property
    def board(self) -> BoardSize:
        return self.table.size

    @property
    def crowded(self) -> bool:
        seats = self.table.seats.values()
        return sum(s.odd for s in seats) > 1.5 * len(seats)


def _best(
    circuit: Circuit, grid: _Grid, shapes: dict[str, Shape], beside: list[PartBeside], rails: RailNets,
    check: Callable[[], None],
) -> _Try | None:  # fmt: skip
    mates = _mates(circuit, shapes)
    best: _Try | None = None
    orders = list(_orders(circuit, shapes, rails))
    for order in orders if len(shapes) <= 30 else orders[:2]:
        table = _Table(circuit, grid, rails)
        for ref in order:
            if ref in table.seats:
                continue
            mate = next((m for m in mates.get(ref, ()) if m not in table.seats), None)
            if not _settle(table, shapes, ref, mate, check):
                break
        else:
            for ref in order:
                if shapes[ref].form not in ("module", "chip"):
                    old = table.take(ref)
                    table.put(ref, table.best_seat(ref, shapes[ref], check) or old)
            try:
                wires = _wire_up(table, beside)
            except NoRoom:
                continue
            score = _score(table, wires) + _out_of_order(table, shapes)
            score += 2 * _against_flow(circuit, table, rails)
            if best is None or score < best.score - 1e-9:
                best = _Try(score, table, wires)
    return best
