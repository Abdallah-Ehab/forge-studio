"""Runs inside the sandbox, as the script of a part that is a drawing spun around an upright axis on its left,
as on a potter's wheel. See imported.py."""

from build123d import Axis, Location, Part, revolve

from forge_mechanical.stdlib.drawing import drawn_area


def build(width: float = 25.0, inner_radius: float = 0.0):
    """`width` is that of the drawing, so the part is twice as wide, and more with an `inner_radius`."""
    if not 0.5 <= width <= 1000 or not 0 <= inner_radius <= 1000:
        raise ValueError("width goes from 0.5 to 1000 mm, and inner_radius from 0 to 1000 mm")
    area = drawn_area("/job/input")
    area = area.scale(width / area.bounding_box().size.X)
    box = area.bounding_box()
    area = area.moved(Location((inner_radius - box.min.X, -box.min.Y, 0)))
    return (Part() + revolve(area, Axis.Y)).rotate(Axis.X, 90)
