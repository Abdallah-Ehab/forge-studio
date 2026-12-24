"""Runs inside the sandbox, as the script of a part that comes from an SVG drawing. See imported.py."""

from build123d import Box, Location, Part, Sketch, extrude, offset

from forge_mechanical.stdlib.drawing import drawn_area


def build(width: float = 50.0, thickness: float = 3.0, wall: float = 0.0, base: float = 0.0):
    """`wall` above 0 makes only a wall around the drawing, and `base` puts a plate below it."""
    if not 1 <= width <= 2000 or not 0.1 <= thickness <= 500:
        raise ValueError("width goes from 1 to 2000 mm, and thickness from 0.1 to 500 mm")
    if not 0 <= wall <= width / 4 or not 0 <= base <= 100:
        raise ValueError("wall goes from 0 to a quarter of the width, and base from 0 to 100 mm")
    area = drawn_area("/job/input")
    area = area.scale(width / area.bounding_box().size.X)
    middle = area.bounding_box().center()
    area = area.moved(Location((-middle.X, -middle.Y, 0)))
    if wall:
        area = Sketch() + offset(area, wall) - area
    body = Part() + extrude(area, amount=thickness + (0.01 if base else 0), dir=(0, 0, 1))
    if base:
        size = area.bounding_box().size
        plate = Box(size.X + 6, size.Y + 6, base).moved(Location((0, 0, base / 2)))
        body = plate + body.moved(Location((0, 0, base - 0.01)))
    return body
