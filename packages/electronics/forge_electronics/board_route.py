"""A two-layer grid router: A* per connection, with rip-up and retry by negotiated congestion (the idea of
PathFinder). Nets may first cross each other at a price that rises every round, until each has its own way.

It keeps the clearances of the board's rules, but it isn't the judge of its own work: see `board_verify`.
"""

import heapq
import math
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field

import numpy as np

from forge_electronics.board import (
    MAX_TRACK,
    RULES,
    Board,
    PlacedPad,
    Track,
    Via,
    hole_box,
    net_needs,
    placed_pads,
)

STEP = 0.3175  # mm: an eighth of 2.54, so tracks pass in the middle between the pins of a header
# mm added to every clearance, because between two grid points a track can come that much closer to a corner.
_SAFETY = 0.035
_NECK_REACH = 4.0  # mm around its pads where a wide track may be narrower
_VIA_COST = 14.0  # as many steps
_ROUNDS = 45
_MAX_CELLS = 2_000_000

Node = int
type Window = tuple[slice, slice]


@dataclass
class RouteResult:
    unrouted: list[tuple[str, str, str]] = field(default_factory=list)  # net, a pad, a pad that isn't joined
    thin: dict[str, tuple[float, float]] = field(default_factory=dict)  # net: (width, wanted)
    stopped: str = ""  # why it ended early
    rounds: int = 0


@dataclass
class _Path:
    nodes: list[Node]
    widths: list[float]
    start: PlacedPad | None  # with the pads that its ends belong to
    end: PlacedPad | None


@dataclass
class _Net:
    name: str
    pads: list[PlacedPad]
    width: float
    neck: float
    wanted: float
    paths: list[_Path] = field(default_factory=list)
    marks: list[tuple[float, int, Window, np.ndarray]] = field(default_factory=list)
    failed: list[tuple[PlacedPad, PlacedPad]] = field(default_factory=list)
    bad: list[tuple[float, np.ndarray, np.ndarray, np.ndarray]] = field(
        default_factory=list
    )  # where it clashes


class _Stop(Exception):
    pass


class _Router:
    def __init__(self, board: Board, keep: set[str], poll: Callable[[], bool], deadline: float) -> None:
        self.board, self.rules = board, RULES[board.rules]
        self.nx, self.ny = int(board.width / STEP) + 1, int(board.height / STEP) + 1
        self.size = self.nx * self.ny
        if 2 * self.size > _MAX_CELLS:
            raise ValueError("the board is too large for the router")
        self.xs, self.ys = np.arange(self.nx) * STEP, np.arange(self.ny) * STEP
        self.poll, self.deadline = poll, deadline
        self.pads = placed_pads(board)
        self.via = self.rules.via / 2
        needs = net_needs(board)
        by_net: dict[str, list[PlacedPad]] = {}
        for pad in self.pads:
            if pad.net:
                by_net.setdefault(pad.net, []).append(pad)
        self.nets: dict[str, _Net] = {}
        for name, pads in by_net.items():
            if len(pads) < 2 or name in keep:
                continue
            wanted = needs[name].width
            width = min(wanted, MAX_TRACK)
            neck = max(self.rules.track, round(width / 2 * 20) / 20)
            self.nets[name] = _Net(name, pads, width, min(neck, width), wanted)
            self.nets[name].failed = [(pads[0], pad) for pad in pads[1:]]  # until they are joined
        halves = {n.width / 2 for n in self.nets.values()} | {n.neck / 2 for n in self.nets.values()}
        self.halves = sorted(halves | {self.rules.track / 2, self.via})
        self.static = {h: self._static(h, keep) for h in self.halves}
        self.used = {h: np.zeros((2, self.ny, self.nx), np.int16) for h in self.halves}
        self.history = np.zeros((2, self.ny, self.nx), np.float32)
        self.holes = self._hole_map()

    # --- Which cells are free ---

    def _window(self, x0: float, y0: float, x1: float, y1: float) -> Window:
        return (
            slice(max(0, math.floor(y0 / STEP)), max(0, min(self.ny, math.ceil(y1 / STEP) + 1))),
            slice(max(0, math.floor(x0 / STEP)), max(0, min(self.nx, math.ceil(x1 / STEP) + 1))),
        )

    def _near_pad(self, pad: PlacedPad, reach: float) -> tuple[Window, np.ndarray]:
        """The cells closer than `reach` to the copper of a pad."""
        w, h = pad.w / 2 + reach, pad.h / 2 + reach
        window = self._window(pad.x - w, pad.y - h, pad.x + w, pad.y + h)
        dx = np.abs(self.xs[window[1]] - pad.x)[None, :]
        dy = np.abs(self.ys[window[0]] - pad.y)[:, None]
        if pad.round:
            return window, np.hypot(dx, dy) < pad.w / 2 + reach
        return window, np.hypot(np.maximum(dx - pad.w / 2, 0), np.maximum(dy - pad.h / 2, 0)) < reach

    def _near_line(
        self, a: tuple[float, float], b: tuple[float, float], reach: float
    ) -> tuple[Window, np.ndarray]:
        window = self._window(
            min(a[0], b[0]) - reach, min(a[1], b[1]) - reach, max(a[0], b[0]) + reach, max(a[1], b[1]) + reach
        )
        x, y = self.xs[window[1]][None, :] - a[0], self.ys[window[0]][:, None] - a[1]
        dx, dy = b[0] - a[0], b[1] - a[1]
        length = dx * dx + dy * dy
        t = np.clip((x * dx + y * dy) / length, 0, 1) if length else 0.0
        return window, np.hypot(x - t * dx, y - t * dy) < reach

    def _pad_layers(self, pad: PlacedPad) -> tuple[int, ...]:
        return (0, 1) if pad.drill else (0,)

    def _static(self, half: float, keep: set[str]) -> np.ndarray:
        """How many fixed things keep the middle of a track (or via) with this half width away from a cell."""
        out = np.zeros((2, self.ny, self.nx), np.int16)
        gap = self.rules.clearance + half + _SAFETY
        for pad in self.pads:
            window, near = self._near_pad(pad, gap)
            for layer in self._pad_layers(pad):
                out[layer][window] += near
        for hole in self.board.holes:
            box = hole_box(hole)
            r = (box[2] - box[0]) / 2 + half
            window, near = self._near_line((hole.x, hole.y), (hole.x, hole.y), r)
            for layer in (0, 1):
                out[layer][window] += near
        for t in self.board.tracks:
            if t.net in keep:
                for a, b in zip(t.points, t.points[1:], strict=False):
                    window, near = self._near_line(a, b, gap + t.width / 2)
                    out[0 if t.layer == "top" else 1][window] += near
        for v in self.board.vias:
            if v.net in keep:
                window, near = self._near_line((v.x, v.y), (v.x, v.y), gap + v.diameter / 2)
                for layer in (0, 1):
                    out[layer][window] += near
        rim = self.rules.edge + half
        beyond_x = (self.xs < rim) | (self.xs > self.board.width - rim)
        beyond_y = (self.ys < rim) | (self.ys > self.board.height - rim)
        out[:, :, beyond_x] += 1
        out[:, beyond_y, :] += 1
        return out

    def _hole_map(self) -> np.ndarray:
        """Where the hole of a via would come too close to another hole, whatever its net."""
        out = np.zeros((self.ny, self.nx), bool)
        gap = self.rules.hole_gap + self.rules.via_drill / 2 + _SAFETY
        kept = [(v.x, v.y, v.drill) for v in self.board.vias if v.net not in self.nets]
        for pad in self.pads:
            if not pad.drill:  # a hole in a surface pad would suck the solder away
                window, near = self._near_pad(pad, self.via)
                out[window] |= near
        for x, y, drill in [*((p.x, p.y, p.drill) for p in self.pads if p.drill), *kept]:
            window, near = self._near_line((x, y), (x, y), gap + drill / 2)
            out[window] |= near
        return out

    def _free(self, net: _Net, half: float) -> np.ndarray:
        """Cells where only the net's own pads are near."""
        count = self.static[half].copy()
        gap = self.rules.clearance + half + _SAFETY
        for pad in net.pads:
            window, near = self._near_pad(pad, gap)
            for layer in self._pad_layers(pad):
                count[layer][window] -= near
        return count == 0

    # --- One net ---

    def rip(self, net: _Net) -> None:
        for half, layer, window, near in net.marks:
            self.used[half][layer][window] -= near
        net.marks, net.paths = [], []
        net.failed = [(net.pads[0], pad) for pad in net.pads[1:]]  # until they are joined

    def _mark(self, net: _Net, path: _Path) -> None:
        """Note what other nets have to stay away from."""
        for a, b, width in self._pieces(path):
            layers = (0, 1) if a[0] != b[0] else (a[0],)
            mine = self.via if a[0] != b[0] else width / 2
            for half in self.halves:
                window, near = self._near_line(a[1:], b[1:], self.rules.clearance + half + mine + _SAFETY)
                for layer in layers:
                    self.used[half][layer][window] += near
                    net.marks.append((half, layer, window, near))

    def _spot(self, node: Node) -> tuple[int, float, float]:
        layer, rest = divmod(node, self.size)
        y, x = divmod(rest, self.nx)
        return layer, x * STEP, y * STEP

    def _pieces(
        self, path: _Path
    ) -> Iterable[tuple[tuple[int, float, float], tuple[int, float, float], float]]:
        """Straight pieces of one width, and vias as pieces that change the layer."""
        nodes, widths = path.nodes, path.widths
        spots = [self._spot(n) for n in nodes]
        start = 0
        for n in range(1, len(nodes)):
            a, b = spots[n - 1], spots[n]
            if a[0] != b[0]:
                if start < n - 1:
                    yield spots[start], a, min(widths[start:n])
                yield a, b, 0.0
                start = n
                continue
            wide = min(widths[n - 1], widths[n])
            if n + 1 < len(nodes) and spots[n + 1][0] == b[0]:
                c = spots[n + 1]
                straight = (
                    abs((b[1] - a[1]) - (c[1] - b[1])) < 1e-6 and abs((b[2] - a[2]) - (c[2] - b[2])) < 1e-6
                )
                if straight and min(widths[n], widths[n + 1]) == wide:
                    continue
            yield spots[start], b, wide
            start = n

    def route(self, net: _Net, price: float, *, hard: bool) -> None:
        """Connect the net's pads, from nothing. Other nets' tracks cost `price`, or are walls with `hard`."""
        self.rip(net)
        wide = self._free(net, net.width / 2)
        narrow = wide
        if net.neck < net.width:
            zone = np.zeros_like(wide)
            for pad in net.pads:
                window, near = self._near_pad(pad, _NECK_REACH)
                zone[:, window[0], window[1]] |= near
            narrow = self._free(net, net.neck / 2) & zone
        holes = self._free(net, self.via).all(axis=0) & ~self.holes
        if hard:
            wide = wide & (self.used[net.width / 2] == 0)
            narrow = narrow & (self.used[net.neck / 2] == 0)
            holes = holes & (self.used[self.via] == 0).all(axis=0)
            cost = np.ones_like(self.history)
            via_cost = np.full((self.ny, self.nx), _VIA_COST)
        else:
            # Near its pads, a net makes itself narrow before it gets in another one's way.
            wide = wide & ~(narrow & (self.used[net.width / 2] > 0)) if net.neck < net.width else wide
            others = np.where(wide, self.used[net.width / 2], self.used[net.neck / 2])
            cost = 1 + self.history + price * others
            via_cost = _VIA_COST + price * self.used[self.via].sum(axis=0) * 2
        cost[0] *= self.rules.top_cost
        cost = np.where(wide, cost, cost * 1.4)
        ok = wide | narrow
        open_, costs = ok.tobytes(), cost.ravel().tolist()
        via_ok = holes & ok.all(axis=0)
        via_costs = via_cost.ravel().tolist()

        ends, lost = {}, []
        for n, pad in enumerate(net.pads):
            ends[n] = self._ends(pad, ok)
        tree: dict[Node, PlacedPad | None] = {node: net.pads[0] for node in ends[0]}
        away = {n: math.dist((p.x, p.y), (net.pads[0].x, net.pads[0].y)) for n, p in enumerate(net.pads) if n}
        waiting = set(away)
        while waiting:
            # The nearest pad next. One target at a time keeps the search short.
            n = min(waiting, key=away.__getitem__)
            path = (
                self._search(tree, set(ends[n]), open_, costs, via_ok.tobytes(), via_costs)
                if ends[n]
                else None
            )
            if path is None:
                waiting.discard(n)
                lost.append(n)
                net.failed = [(net.pads[0], net.pads[m]) for m in sorted({*waiting, *lost})]
                continue
            widths = [net.width if wide.flat[node] else net.neck for node in path]
            done = _Path(path, widths, tree.get(path[0]), net.pads[n])
            net.paths.append(done)
            self._mark(net, done)
            for k, node in enumerate(path):
                tree.setdefault(node, None)
                if k and path[k - 1] // self.size != node // self.size:
                    at = self._spot(node)[1:]
                    window, near = self._near_line(
                        at, at, self.rules.hole_gap + self.rules.via_drill + _SAFETY
                    )
                    via_ok[window] &= ~near
            tree.update(dict.fromkeys(ends[n], net.pads[n]))
            waiting.discard(n)
            net.failed = [(net.pads[0], net.pads[m]) for m in sorted({*waiting, *lost})]
            for m in waiting:
                pad = net.pads[m]
                away[m] = min(away[m], *(math.dist((pad.x, pad.y), self._spot(node)[1:]) for node in path))

    def _ends(self, pad: PlacedPad, ok: np.ndarray) -> list[Node]:
        """The free grid point nearest to a pad's middle, on each of its layers."""
        r = 3
        cx, cy = round(pad.x / STEP), round(pad.y / STEP)
        best = None
        for y in range(max(0, cy - r), min(self.ny, cy + r + 1)):
            for x in range(max(0, cx - r), min(self.nx, cx + r + 1)):
                dx, dy = abs(x * STEP - pad.x), abs(y * STEP - pad.y)
                inside = math.hypot(dx, dy) < pad.w / 2 if pad.round else dx < pad.w / 2 and dy < pad.h / 2
                layers = [n for n in self._pad_layers(pad) if ok[n, y, x]]
                if inside and layers and (best is None or dx + dy < best[0]):
                    best = dx + dy, [n * self.size + y * self.nx + x for n in layers]
        return best[1] if best else []

    def _search(
        self, sources: Iterable[Node], targets: set[Node], open_: bytes, costs: list[float],
        via_ok: bytes, via_costs: list[float],
    ) -> list[Node] | None:  # fmt: skip
        self._look()
        nx, size = self.nx, self.size
        flat = [t % size for t in targets]
        tx0, tx1 = min(t % nx for t in flat), max(t % nx for t in flat)
        ty0, ty1 = min(t // nx for t in flat), max(t // nx for t in flat)
        cheapest = min(1.0, self.rules.top_cost)

        def ahead(node: Node) -> float:
            y, x = divmod(node % size, nx)
            dx = tx0 - x if x < tx0 else x - tx1 if x > tx1 else 0
            dy = ty0 - y if y < ty0 else y - ty1 if y > ty1 else 0
            return cheapest * (dx + dy - 0.586 * min(dx, dy))

        moves = [(step, 1.0, 0, 0) for step in (1, -1, nx, -nx)]
        moves += [(dy + dx, 1.414, dx, dy) for dx in (1, -1) for dy in (nx, -nx)]
        best = {node: 0.0 for node in sources}
        came: dict[Node, tuple[Node, int]] = {}
        heap = [(ahead(node), 0.0, node, 0) for node in best]
        heapq.heapify(heap)
        push, pop = heapq.heappush, heapq.heappop
        count = 0
        # Cells at the rim are never free, so steps don't wrap around.
        while heap:
            _, so_far, node, heading = pop(heap)
            if so_far > best[node]:
                continue
            if node in targets:
                path = [node]
                while node in came:
                    node = came[node][0]
                    path.append(node)
                return path[::-1]
            count += 1
            if count % 4000 == 0:
                self._look()
            for step, length, one, two in moves:
                other = node + step
                # Slanted steps need both corners free, or they'd cut one.
                if not open_[other] or (one and not (open_[node + one] and open_[node + two])):
                    continue
                g = so_far + length * costs[other] + (0 if step == heading or not heading else 0.35)
                if g < best.get(other, math.inf):
                    best[other] = g
                    came[other] = (node, step)
                    push(heap, (g + ahead(other), g, other, step))
            under = node % size
            if via_ok[under]:
                other = node + size if node < size else node - size
                g = so_far + via_costs[under]
                if g < best.get(other, math.inf):
                    best[other] = g
                    came[other] = (node, 0)
                    push(heap, (g + ahead(other), g, other, 0))
        return None

    def _look(self) -> None:
        if self.poll():
            raise _Stop("it was stopped")
        if time.monotonic() > self.deadline:
            raise _Stop("the time was up")

    # --- All nets ---

    def clashes(self, net: _Net) -> int:
        """How many of the net's cells are too close to another net. Those cells get dearer for everybody."""
        if not net.paths:
            return 0
        net.bad = []
        for half, layer, window, near in net.marks:
            self.used[half][layer][window] -= near
        total = 0
        for path in net.paths:
            nodes = np.array(path.nodes)
            layer, y, x = nodes // self.size, nodes % self.size // self.nx, nodes % self.size % self.nx
            for width in set(path.widths):
                mine = np.array(path.widths) == width
                bad = self.used[width / 2][layer[mine], y[mine], x[mine]] > 0
                total += int(bad.sum())
                net.bad.append((width / 2, layer[mine][bad], y[mine][bad], x[mine][bad]))
                np.add.at(self.history, (layer[mine][bad], y[mine][bad], x[mine][bad]), 0.6)
            for n in np.nonzero(np.diff(layer))[0]:
                if self.used[self.via][:, y[n], x[n]].any():
                    total += 1
                    both, at = np.array([0, 1]), np.ones(2, int)
                    net.bad.append((self.via, both, at * y[n], at * x[n]))
                    self.history[:, y[n], x[n]] += 0.6
        for half, layer, window, near in net.marks:
            self.used[half][layer][window] += near
        return total

    def _in_the_way(self, net: _Net) -> set[str]:
        """The nets that this one was found too close to. They have to move too, or it may never find a
        way."""
        out = set()
        for other in self.nets.values():
            if other is net:
                continue
            for half, layer, (rows, columns), near in other.marks:
                for bad_half, layers, y, x in net.bad:
                    inside = (
                        (layers == layer) & (y >= rows.start) & (y < rows.stop)
                        & (x >= columns.start) & (x < columns.stop)
                    )  # fmt: skip
                    if half == bad_half and near[y[inside] - rows.start, x[inside] - columns.start].any():
                        out.add(other.name)
        return out

    def run(self, progress: Callable[[float, str], None]) -> RouteResult:
        out = RouteResult()

        def reach(net: _Net) -> float:
            xs, ys = [p.x for p in net.pads], [p.y for p in net.pads]
            return max(xs) - min(xs) + max(ys) - min(ys) + 20 * len(net.pads)

        order = sorted(self.nets.values(), key=reach)
        price = 1.0
        grace = 0.0
        try:
            for n, net in enumerate(order):
                progress(0.4 * n / len(order), f"routing {net.name}")
                self.route(net, price, hard=False)
            for number in range(_ROUNDS):
                clashing = [net for net in order if self.clashes(net)]
                if not clashing:
                    break
                out.rounds = number + 1
                progress(
                    0.4 + 0.5 * number / _ROUNDS,
                    f"round {number + 1}: {len(clashing)} nets still in each other's way",
                )
                price = min(price * 1.35, 60)
                moving = {net.name for net in clashing}
                for net in clashing:
                    moving |= self._in_the_way(net)
                # Another order every round, so that it isn't always the same net that gives way.
                again = [net for net in order if net.name in moving]
                for net in again if number % 2 else again[::-1]:
                    self.route(net, price, hard=False)
        except _Stop as stop:
            out.stopped = str(stop)
            grace = 8.0
        self._settle(order, out, grace)
        for net in order:
            out.unrouted += [(net.name, f"{a.ref}.{a.pin}", f"{b.ref}.{b.pin}") for a, b in net.failed]
            if net.paths and net.width < net.wanted - 1e-6:
                out.thin[net.name] = (net.width, net.wanted)
        return out

    def _settle(self, order: list[_Net], out: RouteResult, grace: float) -> None:
        """Take out what still crosses, and route it again around the rest, narrower if there's no other
        way."""
        if grace:
            self.deadline = time.monotonic() + grace
            self.poll = lambda: False
        while True:
            worst = max(order, key=self.clashes, default=None)
            if worst is None or not self.clashes(worst):
                break
            self.rip(worst)
        open_nets = [net for net in order if net.failed]
        try:
            for net in open_nets:
                for width in dict.fromkeys((net.width, net.neck, self.rules.track)):
                    net.width, net.neck = width, min(net.neck, width)
                    self.route(net, 0, hard=True)
                    if not net.failed:
                        break
        except _Stop as stop:
            out.stopped = out.stopped or str(stop)

    def result(self) -> tuple[list[Track], list[Via]]:
        tracks, vias = [], []
        for net in self.nets.values():
            for path in net.paths:
                current: Track | None = None
                pieces = list(self._pieces(path))
                for a, b, width in pieces:
                    if a[0] != b[0]:
                        vias.append(
                            Via(
                                net=net.name,
                                x=_r(a[1]),
                                y=_r(a[2]),
                                diameter=self.rules.via,
                                drill=self.rules.via_drill,
                            )
                        )
                        current = None
                        continue
                    layer = "top" if a[0] == 0 else "bottom"
                    if current is None or current.width != width:
                        current = Track(net=net.name, layer=layer, width=width, points=[(_r(a[1]), _r(a[2]))])
                        tracks.append(current)
                    current.points.append((_r(b[1]), _r(b[2])))
                for node, width, pad in (
                    (path.nodes[0], path.widths[0], path.start),
                    (path.nodes[-1], path.widths[-1], path.end),
                ):
                    layer, x, y = self._spot(node)
                    # From the grid to the exact middle of the pad, within its copper.
                    if pad and math.dist((x, y), (pad.x, pad.y)) > 1e-3:
                        tracks.append(
                            Track(
                                net=net.name, layer="top" if layer == 0 else "bottom",
                                width=min(width, pad.w, pad.h), points=[(_r(x), _r(y)), (pad.x, pad.y)],
                            )
                        )  # fmt: skip
        return tracks, vias


def _r(v: float) -> float:
    return round(v, 4)


def route(
    board: Board,
    *,
    keep: Iterable[str] = (),
    seconds: float = 60,
    stopped: Callable[[], bool] = lambda: False,
    progress: Callable[[float, str], None] = lambda *_: None,
) -> RouteResult:
    """Draw the tracks of every net that isn't in `keep`, replacing its old ones. After `seconds`, or when
    `stopped` says so, it keeps what is finished and doesn't clash."""
    kept = set(keep)
    router = _Router(board, kept, stopped, time.monotonic() + seconds)
    result = router.run(progress)
    tracks, vias = router.result()
    board.tracks = [t for t in board.tracks if t.net in kept] + tracks
    board.vias = [v for v in board.vias if v.net in kept] + vias
    board.routed = True
    return result
