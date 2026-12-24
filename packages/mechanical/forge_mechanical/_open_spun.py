"""Runs inside the sandbox, as the script of a part that is a drawing spun around an upright axis on its left,
as on a potter's wheel. See imported.py."""

from build123d import Axis, Location, Part, revolve

from forge_mechanical.stdlib.drawing import drawn_area


def build(width: float = 25.0, inner_radius: float = 0.0):
    """`width` is that of the drawing, so the part is twice as wide, and more with an `inner_radius`."""
    if not 0.5 <= width <= 1000 or not 0 <= inner_radius <= 1000:
        raise ValueError("width goes from 0.5 to 1000 mm, and inner_radius from 0 to 1000 mm")
    area, drawn, left = drawn_area("/job/input")
    # `scale` works around the shape's own place, so the left side of the drawing goes there first. Measured
    # boxes are a hair too large, and a shape that is a hair away from the axis can't be spun: hence `round`.
    area = area.moved(Location((-round(left, 5), 0, 0))) if round(left, 5) else area
    offset = area.position.X
    area = area.scale(width / drawn)
    # What was at x is now at offset + (x - offset) * scale. The left side was at 0.
    shift = inner_radius - offset * (1 - width / drawn)
    area = area.moved(Location((round(shift, 9), -area.bounding_box().min.Y, 0)))
    return (Part() + revolve(area, Axis.Y)).rotate(Axis.X, 90)
