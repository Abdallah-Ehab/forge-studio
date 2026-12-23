"""Cutting a part into pieces that fit a printer, with holes for pins that line the pieces up.

Pieces keep the coordinates of the whole part. All numbers are in mm.
"""

from collections.abc import Sequence
from dataclasses import dataclass, field

import numpy as np
from build123d import Align, Box, GeomType, Pos
from build123d.topology import Face, Shape
from forge_core.errors import ValidationFailed

from forge_mechanical.fastening import missing, rod_between
from forge_mechanical.report import cylinders_of

AXES = "xyz"
MAX_PIECES = 6
ROOM_LEFT = 4.0  # kept free on the bed, for a brim
PIN_SIZES = (5.0, 4.0, 3.0, 2.0)
_SHORTEST = 5.0  # of a piece
_TINY = 1e-6
_GRID = 120  # points along the longer side of a cut


@dataclass(frozen=True)
class Cut:
    at: float
    area: float  # mm^2 to glue
    pins: list[np.ndarray] = field(default_factory=list)


@dataclass(frozen=True)
class Pins:
    diameter: float
    hole: float
    depth: float  # of the hole in each piece
    wall: float  # around the hole

    @property
    def length(self) -> float:
        return 2 * self.depth - 1


def extent(shape: Shape, axis: str) -> tuple[float, float]:
    box, n = shape.bounding_box(), AXES.index(axis)
    return float(tuple(box.min)[n]), float(tuple(box.max)[n])


def slab(shape: Shape, axis: str, low: float | None, high: float | None) -> Shape:
    """The material between two planes. None is the end of the part."""
    box, n = shape.bounding_box(), AXES.index(axis)
    start, end = np.array(tuple(box.min)) - 1, np.array(tuple(box.max)) + 1
    if low is not None:
        start[n] = low
    if high is not None:
        end[n] = high
    keep = Pos(*start) * Box(*(end - start), align=(Align.MIN, Align.MIN, Align.MIN))
    out = shape & keep
    if not out or not out.solids():
        raise ValidationFailed("nothing of the part lies between these cuts")
    return out


def _cut_faces(piece: Shape, axis: str, at: float) -> list[Face]:
    """The flat ends that a cut has made."""
    n = AXES.index(axis)
    return [
        f
        for f in piece.faces()
        if f.geom_type == GeomType.PLANE
        and abs(tuple(f.center())[n] - at) < 1e-4
        and abs(tuple(f.normal_at(f.center()))[n]) > 1 - 1e-6
    ]


# --- Pins -----------------------------------------------------------------------------------------


def _outline(face: Face, axis: str) -> np.ndarray:
    """The edges of a cut as short lines (n, 2, 2), in the two other axes."""
    keep = [k for k in range(3) if k != AXES.index(axis)]
    lines = []
    for edge in face.edges():
        steps = 1 if edge.geom_type == GeomType.LINE else 24
        points = np.array([tuple(edge.position_at(t)) for t in np.linspace(0, 1, steps + 1)])[:, keep]
        lines.append(np.stack([points[:-1], points[1:]], axis=1))
    return np.concatenate(lines)


def _room(face: Face, axis: str, needed: float) -> np.ndarray:
    """Points in the face that are at least `needed` away from its edges."""
    lines = _outline(face, axis)
    low, high = lines.reshape(-1, 2).min(axis=0), lines.reshape(-1, 2).max(axis=0)
    if min(high - low) < 2 * needed:
        return np.zeros((0, 2))
    step = max(0.25, float(max(high - low)) / _GRID)
    # Starts at the middle, so that a pin of a narrow wall is in the middle of it.
    axes = [(a + b) / 2 + step * np.arange(-int((b - a) / 2 / step), int((b - a) / 2 / step) + 1)
            for a, b in zip(low, high, strict=True)]  # fmt: skip
    points = np.stack(np.meshgrid(*axes, indexing="ij"), axis=-1).reshape(-1, 2)
    inside = np.zeros(len(points), dtype=bool)
    away = np.full(len(points), np.inf)
    for a, b in lines:
        d = b - a
        t = np.clip((points - a) @ d / max(float(d @ d), _TINY), 0, 1)
        away = np.minimum(away, np.linalg.norm(points - a - t[:, None] * d, axis=1))
        if a[1] != b[1]:  # count how often a line to the right crosses the outline
            crosses = (a[1] > points[:, 1]) != (b[1] > points[:, 1])
            inside ^= crosses & (points[:, 0] < a[0] + (points[:, 1] - a[1]) * d[0] / d[1])
    good = inside & (away >= needed - 1e-6)
    # In a wide face, a pin close to the edge would only be weaker, not better placed.
    comfortable = good & (away >= min(3 * needed, float(away[good].max(initial=0)) * 0.6))
    return points[comfortable if comfortable.any() else good]


def _pins_at(whole: Shape, face: Face, axis: str, at: float, pins: Pins) -> list[np.ndarray]:
    """Up to two places, far from each other, with solid material all around the holes."""
    n = AXES.index(axis)
    keep = [k for k in range(3) if k != n]
    points = _room(face, axis, pins.hole / 2 + pins.wall)

    def place(p: np.ndarray) -> np.ndarray:
        out = np.zeros(3)
        out[keep], out[n] = p, at
        return out

    def solid(p: np.ndarray) -> bool:
        reach = np.eye(3)[n] * (pins.depth + pins.wall)
        around = rod_between(place(p) - reach, place(p) + reach, pins.hole + 2 * pins.wall)
        return missing(around, whole) < 1e-3

    found: list[np.ndarray] = []
    for _ in range(12):  # a try costs a boolean operation
        if not len(points) or len(found) == 2:
            break
        middle = points.mean(axis=0) if not found else found[0]
        p = points[np.argmax(np.linalg.norm(points - middle, axis=1))]
        apart = float(np.linalg.norm(p - found[0])) if found else np.inf
        if apart < 3 * pins.hole:
            break
        if solid(p):
            found.append(p)
        points = points[np.linalg.norm(points - p, axis=1) > pins.hole / 2]
    return [place(p) for p in found]


# --- Where to cut ---------------------------------------------------------------------------------


def longest_piece(size: Sequence[float], axis: str, room: Sequence[float]) -> float | None:
    """How long a piece may be along an axis to fit in the room, lying along any of its sides."""
    n = AXES.index(axis)
    width = sorted(float(s) for k, s in enumerate(size) if k != n)
    fits = []
    for k, length in enumerate(room):
        others = sorted(float(r) for j, r in enumerate(room) if j != k)
        if width[0] <= others[0] and width[1] <= others[1]:
            fits.append(float(length))
    return max(fits, default=None)


def _good_place(shape: Shape, axis: str, middle: float, reach: float) -> float:
    """Near `middle`, where the cut meets no round hole and leaves the most to glue."""
    n = AXES.index(axis)
    holes = [
        (c.center.m_as("mm")[n], c.diameter.m_as("mm") / 2 + 1)
        for c in cylinders_of(shape)
        if c.kind == "hole" and abs(c.axis[n]) < 0.5
    ]

    def judge(at: float) -> tuple:
        end = slab(shape, axis, None, at)
        faces = _cut_faces(end, axis, at)
        area = sum(float(f.area) for f in faces)
        through = sum(abs(at - centre) < radius for centre, radius in holes)
        return through, len(end.solids()), -round(area / max(biggest, _TINY), 1), abs(at - middle)

    places = [middle + reach * k / 4 for k in range(-4, 5)] if reach > 0.5 else [middle]
    box = shape.bounding_box().size
    biggest = float(np.prod([v for k, v in enumerate(tuple(box)) if k != n]))
    return min(places, key=judge)


def choose_cuts(shape: Shape, room: Sequence[float], axis: str | None = None) -> tuple[str, list[float]]:
    """The fewest cuts across one axis after which every piece fits. If one direction isn't enough, the cuts
    across the longest side, so that the pieces can be split again."""
    size = tuple(shape.bounding_box().size)
    if min(room) <= 0:
        raise ValidationFailed("the printer is too small to leave room around a piece")
    options = []
    for name in [axis] if axis else AXES:
        length = size[AXES.index(name)]
        if (most := longest_piece(size, name, room)) and most >= _SHORTEST:
            options.append((int(np.ceil(length / most - 1e-9)), -length, name, most))
    if not options:
        name = axis or AXES[int(np.argmax(size))]
        most = min(room[0], room[1])
        options = [(int(np.ceil(size[AXES.index(name)] / most - 1e-9)), 0.0, name, most)]
    options = sorted(o for o in options if o[0] <= MAX_PIECES)
    if not options:
        raise ValidationFailed(f"it would take more than {MAX_PIECES} pieces; use a larger printer")
    problem = ""
    for count, _, name, most in options:
        count = max(count, 2)
        low, high = extent(shape, name)
        step = (high - low) / count
        reach = min((most - step) / 2, 0.2 * step)
        cuts = [_good_place(shape, name, low + step * k, max(reach, 0)) for k in range(1, count)]
        cuts = [round(c, 2) for c in cuts]
        if problem := _loose(shape, name, cuts):
            continue
        return name, cuts
    raise ValidationFailed(problem)


def _bounds(cuts: Sequence[float]) -> list[tuple[float | None, float | None]]:
    ends = [None, *cuts, None]
    return list(zip(ends, ends[1:], strict=False))


def _loose(shape: Shape, axis: str, cuts: Sequence[float]) -> str:
    for number, (low, high) in enumerate(_bounds(cuts), 1):
        if (bodies := len(slab(shape, axis, low, high).solids())) > 1:
            return (
                f"piece {number} would fall apart into {bodies} loose bodies when cut across {axis.upper()} "
                "there; choose other places or another direction"
            )
    return ""


def check_cuts(shape: Shape, axis: str, cuts: Sequence[float]) -> None:
    low, high = extent(shape, axis)
    if not 1 <= len(cuts) < MAX_PIECES:
        raise ValidationFailed(f"give 1 to {MAX_PIECES - 1} cuts")
    ends = [low, *cuts, high]
    if any(b - a < _SHORTEST for a, b in zip(ends, ends[1:], strict=False)):
        raise ValidationFailed(
            f"the cuts must go up, lie between {low:.4g} and {high:.4g} mm along {axis.upper()}, and leave "
            f"pieces of at least {_SHORTEST:g} mm"
        )
    if problem := _loose(shape, axis, cuts):
        raise ValidationFailed(problem)


@dataclass(frozen=True)
class SplitPlan:
    axis: str
    cuts: list[Cut]
    pins: Pins | None

    @property
    def bounds(self) -> list[tuple[float | None, float | None]]:
        return _bounds([c.at for c in self.cuts])


def plan_split(
    shape: Shape, axis: str, places: Sequence[float], clearance: float, wall: float, pin: float | None = None
) -> SplitPlan:
    """Where the pins go. `pin` is their diameter: None chooses the thickest that fits, and 0 is no pins."""
    check_cuts(shape, axis, places)
    low, high = extent(shape, axis)
    ends = [low, *places, high]
    shortest = min(b - a for a, b in zip(ends, ends[1:], strict=False))
    faces = [_cut_faces(slab(shape, axis, None, at), axis, at) for at in places]
    areas = [sum(float(f.area) for f in found) for found in faces]
    best: SplitPlan | None = None
    for diameter in PIN_SIZES if pin is None else (pin,) if pin else ():
        depth = min(3 * diameter, 12.0, shortest / 3)
        if depth < 1.5 * diameter:
            continue
        pins = Pins(diameter, round(diameter + clearance, 3), round(depth, 2), max(wall, 1.0))
        cuts = [
            Cut(at, area, [p for f in found for p in _pins_at(shape, f, axis, at, pins)])
            for at, area, found in zip(places, areas, faces, strict=True)
        ]
        fewest = min(len(c.pins) for c in cuts)
        if fewest and (best is None or fewest > min(len(c.pins) for c in best.cuts)):
            best = SplitPlan(axis, cuts, pins)
        if fewest >= 2:
            break
    if best:
        return best
    if pin:
        raise ValidationFailed(
            f"there isn't room for {pin:g} mm pins at every cut; use thinner ones, or 0 for only glue"
        )
    return SplitPlan(axis, [Cut(a, area) for a, area in zip(places, areas, strict=True)], None)
