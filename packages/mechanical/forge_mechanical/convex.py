"""Cuts a part into pieces without hollows, because only those can be tested quickly for touching.

A solid is cut along its own flat faces, wherever that removes the most empty space. Boxes, plates and
brackets come out nearly exact. Round hollows, such as the inside of a cup, are filled more than they
should be.
"""

import numpy as np
from build123d import GeomType, Keep, Plane
from build123d.topology import Shape, Solid
from scipy.spatial import ConvexHull, QhullError

_SMALL = 0.01  # of the part: so much empty space in a piece doesn't matter, such as a screw hole
_DEEPEST = 6
_FACES = 120  # a part with more flat sides isn't cut; it would take too long
_TRIES = 24


def _points(solid: Shape) -> np.ndarray:
    points, _ = solid.tessellate(0.2, 0.4)
    return np.array([tuple(p) for p in points])


def _hull(points: np.ndarray) -> tuple[np.ndarray, float]:
    """The corners of the smallest shape without hollows around the points, and its volume."""
    try:
        hull = ConvexHull(points)
    except QhullError:
        return points, 0.0
    return points[hull.vertices], float(hull.volume)


def _solids(found: object) -> list[Solid]:
    if found is None:
        return []
    if isinstance(found, Shape):
        return list(found.solids())
    return [s for one in found for s in _solids(one)]  # type: ignore[attr-defined]


def _empty(solid: Solid) -> float:
    return max(_hull(_points(solid))[1] - solid.volume, 0.0)


def _halves(solid: Solid, small: float) -> list[Solid] | None:
    points = _points(solid)
    best: tuple[float, list[Solid]] | None = None
    seen = set[tuple[float, ...]]()
    faces = [f for f in solid.faces() if f.geom_type == GeomType.PLANE]
    for face in sorted(faces, key=lambda f: -f.area):
        normal, middle = face.normal_at(), face.center()
        way = np.array(tuple(normal))
        far = float(way @ np.array(tuple(middle)))
        sign = 1 if tuple(np.round(way, 3)) > (0, 0, 0) else -1
        key = (*np.round(sign * way, 2), round(sign * far, 1))
        side = points @ way - far
        if key in seen or side.max() < 0.1 or side.min() > -0.1:
            continue
        seen.add(key)
        if len(seen) > _TRIES:
            break
        try:
            plane = Plane(middle, z_dir=normal)
            pieces = [s for k in (Keep.TOP, Keep.BOTTOM) for s in _solids(solid.split(plane, keep=k))]
        except Exception:  # the 3D library gives up on some cuts; another one will do
            continue
        if len(pieces) < 2:
            continue
        cost = sum(_empty(p) for p in pieces) + small * len(pieces) / 5
        if best is None or cost < best[0]:
            best = cost, pieces
    return best[1] if best else None


def hull_corners(shape: Shape) -> np.ndarray:
    """The corners of the whole part as if it were wrapped tightly, in mm. Much quicker than the pieces, and
    just as good against something flat, such as a floor."""
    return _hull(_points(shape))[0]


def convex_pieces(shape: Shape) -> tuple[list[np.ndarray], float]:
    """The corners of each piece in mm, and how much too large all of them are together, as a share of the
    part's volume."""
    total = sum(float(s.volume) for s in shape.solids())
    small = _SMALL * total
    out: list[np.ndarray] = []
    filled = 0.0

    def cut(solid: Solid, depth: int) -> None:
        nonlocal filled
        corners, volume = _hull(_points(solid))
        empty = volume - solid.volume
        if empty > small and solid.volume > small and depth < _DEEPEST and len(solid.faces()) <= _FACES:
            if halves := _halves(solid, small):
                for half in halves:
                    cut(half, depth + 1)
                return
        if volume > 0:
            out.append(corners)
            filled += max(empty, 0.0)

    for solid in shape.solids():
        cut(solid, 0)
    return out, filled / total if total else 0.0
