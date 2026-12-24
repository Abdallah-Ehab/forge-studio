"""Making one shape out of two: joined, or with one cut out of the other. All numbers are in mm."""

import numpy as np
from build123d import Kind, Part, offset
from build123d.topology import Compound, Shape
from forge_core.errors import ValidationFailed
from forge_core.schemas import CombineWay

from forge_mechanical.geometry import placed

_LEAST = 1e-3  # mm^3; less is only rounding


def _volume(shape: Shape) -> float:
    return sum(s.volume for s in shape.solids())


def grown(shape: Shape, gap: float) -> Shape:
    """The shape with this much more on every side."""
    if gap <= 0:
        return shape
    try:
        out = offset(shape.solids(), gap, kind=Kind.INTERSECTION)
        # An offset that went wrong is often inside out or smaller.
        if out.is_valid and _volume(out) > _volume(shape):
            return out
    except Exception:  # OpenCascade raises many types here
        pass
    raise ValidationFailed("Forge can't leave a gap around this shape; use 0, or move or enlarge it yourself")


def combine(
    first: Shape, second: Shape, places: list[np.ndarray], way: CombineWay, gap: float = 0.0
) -> Shape:
    """`places` are the poses of `second` in the coordinates of `first`, in which the result is as well. There
    is one for each copy of it."""
    whole = grown(second, gap)
    others = [placed(whole, place) for place in places]
    if way == "join":
        out = first
        for other in others:
            out = out + other
        most = len(first.solids()) + (len(second.solids()) - 1 if len(others) == 1 else 0)
        if len(out.solids()) > most:
            raise ValidationFailed("they don't touch, so they can't become one part; move them together")
    else:
        if way == "cut":
            out = first
            for other in others:
                out = out - other
                if not out or not out.solids():
                    break
        else:
            out = first & others[0]
        left = _volume(out) if out else 0.0
        if way == "cut" and _volume(first) - left < _LEAST:
            raise ValidationFailed("they don't overlap, so there is nothing to cut out")
        if left < _LEAST:
            raise ValidationFailed("nothing would be left")
    solids = out.solids()
    return solids[0] if len(solids) == 1 else Part() + Compound(children=list(solids))
