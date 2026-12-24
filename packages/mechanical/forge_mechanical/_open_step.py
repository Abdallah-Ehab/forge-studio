"""Runs inside the sandbox, as the script of a part that comes from a STEP file. See imported.py."""

from build123d import Compound, Location, import_step

MOST_BODIES = 300


def build(scale: float = 1.0):
    if not 0.001 <= scale <= 1000:
        raise ValueError("scale must be between 0.001 and 1000")
    solids = import_step("/job/input").solids()
    if not solids:
        raise ValueError("there is no solid body in this file, only surfaces or lines")
    if len(solids) > MOST_BODIES:
        raise ValueError(f"it has {len(solids)} bodies, and {MOST_BODIES} is the most. Save fewer of them")
    shape = solids[0] if len(solids) == 1 else Compound(children=list(solids))
    if scale != 1:
        shape = shape.scale(scale)
    box = shape.bounding_box()
    return shape.moved(Location((-box.center().X, -box.center().Y, -box.min.Z)))
