"""Runs inside the sandbox, as the script of a part that comes from an SVG drawing. See imported.py."""

from typing import Any

from build123d import Box, Face, Location, Part, Sketch, Wire, extrude, import_svg, offset

MOST_SHAPES = 1500


def is_white(shape) -> bool:
    return shape.color is not None and min(tuple(shape.color)[:3]) > 0.95


def painted(faces) -> Any:
    """The dark areas, as on paper: what comes later covers what came before, and white is no material."""
    area: Any = Sketch()
    for face in faces:
        if not is_white(face):
            area = area + face
        elif area.faces():
            area = area - face
    return area


def outlined(wires) -> Any:
    """For drawings with lines only: a closed line is an edge of the part, and one inside it is a hole."""
    area: Any = Sketch()
    for face in sorted((Face(w) for w in wires if w.is_closed), key=lambda f: -f.area):
        inside = area.faces() and any(f.is_inside(face.center()) for f in area.faces())
        area = area - face if inside else area + face
    return area


def build(width: float = 50.0, thickness: float = 3.0, wall: float = 0.0, base: float = 0.0):
    """`wall` above 0 makes only a wall around the drawing, and `base` puts a plate below it."""
    if not 1 <= width <= 2000 or not 0.1 <= thickness <= 500:
        raise ValueError("width goes from 1 to 2000 mm, and thickness from 0.1 to 500 mm")
    if not 0 <= wall <= width / 4 or not 0 <= base <= 100:
        raise ValueError("wall goes from 0 to a quarter of the width, and base from 0 to 100 mm")
    shapes = import_svg("/job/input")
    if len(shapes) > MOST_SHAPES:
        raise ValueError(f"the drawing has {len(shapes)} shapes, and {MOST_SHAPES} is the most")
    faces = [s for s in shapes if isinstance(s, Face)]
    area = painted(faces) if faces else outlined([s for s in shapes if isinstance(s, Wire)])
    if not area.faces():
        raise ValueError(
            "there is no filled shape and no closed line in this drawing. Letters must be turned into paths "
            "first, in the drawing program"
        )
    box = area.bounding_box()
    middle = box.center()
    area = area.moved(Location((-middle.X, -middle.Y, 0))).scale(width / box.size.X)
    if wall:
        wider = Sketch() + offset(area, wall)
        area = wider - area
    body = Part() + extrude(area, amount=thickness + (0.01 if base else 0), dir=(0, 0, 1))
    if base:
        size = area.bounding_box().size
        plate = Box(size.X + 6, size.Y + 6, base).moved(Location((0, 0, base / 2)))
        body = plate + body.moved(Location((0, 0, base - 0.01)))
    return body
