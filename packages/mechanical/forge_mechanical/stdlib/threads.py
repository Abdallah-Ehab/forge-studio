"""Things with a screw thread that is made to be printed: a jar with its lid, and a large screw with its nut.

The thread is much coarser than on metal screws, and its sides lean by 45 degrees, so it prints standing up
without support. Two things fit when pitch, clearance and diameter are the same."""

from math import cos, radians, sin, sqrt

from build123d import (
    Axis,
    Face,
    Helix,
    Location,
    Part,
    Polyline,
    RegularPolygon,
    SweepFrame,
    Wire,
    extrude,
    revolve,
    sweep,
)

from forge_mechanical.stdlib._base import Mm, as_part, cyl, generator, positive, solid

_DEPTH, _FOOT, _TIP = 0.3, 0.7, 0.1  # of the pitch
_SUNK = 0.1  # of the pitch, that the ridge begins inside the wall, so that both become one


def _ridge(radius: float, pitch: float, low: float, high: float, *, inward: bool = False) -> Part:
    """A right-hand thread between two heights, on the outside of a round wall or the inside of a hole."""
    # Its slanted sides go on into the wall. With a corner right on the wall, the two can't always be joined.
    root = (_FOOT / 2 + _SUNK) * pitch
    height = high - low - 2 * root
    if height < 0.5 * pitch:
        raise ValueError(f"the thread needs {2 * root + 0.5 * pitch + 0.9:.1f} mm of height at this pitch")
    if height > 40 * pitch:
        raise ValueError("a thread can have 40 turns; take a larger pitch")
    way = -1 if inward else 1
    foot, tip = radius - way * _SUNK * pitch, radius + way * _DEPTH * pitch
    side = [(foot, -root), (tip, -_TIP * pitch / 2), (tip, _TIP * pitch / 2), (foot, root)]
    outline = Face(Wire(Polyline(*[(x, 0, low + root + z) for x, z in side], close=True).edges()))
    path = Helix(pitch=pitch, height=height, radius=radius).moved(Location((0, 0, low + root)))
    return solid(sweep(outline, path=path, frame=SweepFrame.FRENET))


def _with(body: Part, ridge: Part) -> Part:
    """Both as one. The geometry kernel sometimes returns nonsense for a long thread without saying so."""
    made = as_part(body + ridge)
    if not body.volume < made.volume < body.volume + ridge.volume or not made.is_valid:
        raise ValueError("the thread can't be joined with these dimensions; change the pitch a little")
    return made


def _ring(points: list[tuple[float, float]]) -> Part:
    """A shape that is round, from its outline of radius and height."""
    return solid(revolve(Face(Wire(Polyline(*[(r, 0, z) for r, z in points], close=True).edges())), Axis.Z))


def _loose(clearance: float, pitch: float) -> None:
    """Half the height of the thread must still hold."""
    most = _DEPTH * pitch / 2
    if not 0.1 <= clearance <= most + 1e-9:
        raise ValueError(f"the clearance goes from 0.1 to {most:g} mm. Looser threads don't hold")


def _neck(diameter: float, wall: float, pitch: float, clearance: float) -> float:
    """Radius of the neck of a jar, so that the closed lid is as wide as the jar."""
    positive(diameter=diameter, wall=wall)
    if not 2 <= pitch <= 10:
        raise ValueError("the pitch goes from 2 to 10 mm")
    _loose(clearance, pitch)
    if wall < max(0.8, 0.4 + _SUNK * pitch):
        raise ValueError(f"the wall must be at least {max(0.8, 0.4 + _SUNK * pitch):g} mm at this pitch")
    radius = diameter / 2 - wall - _DEPTH * pitch - clearance
    if radius - wall < 4:
        raise ValueError("there is no room left inside; take a larger diameter, or a smaller wall or pitch")
    return radius


@generator("Jar for a screw lid", "everyday")
def jar(
    diameter: Mm = 50,
    height: Mm = 60,
    wall: Mm = 2,
    floor: Mm = 2,
    neck_height: Mm = 10,
    pitch: Mm = 4,
    clearance: Mm = 0.3,
) -> Part:
    """Round jar with a thread around its neck. Make a screw_lid with the same diameter, wall, neck_height,
    pitch and clearance for it. Closed, the lid is turned over and its open side is neck_height minus 0.5 mm
    below the top of the jar."""
    positive(height=height, floor=floor, neck_height=neck_height)
    neck, outside = _neck(diameter, wall, pitch, clearance), diameter / 2
    shoulder = height - neck_height
    slope = neck + shoulder - wall * sqrt(2)  # radius + height along the slanted wall below the shoulder
    if slope - (outside - wall) <= floor:
        raise ValueError("the jar is too low for its neck; make it higher, or neck_height smaller")
    body = _ring([
        (0, 0), (outside, 0), (outside, shoulder), (neck, shoulder), (neck, height), (neck - wall, height),
        (neck - wall, slope - (neck - wall)), (outside - wall, slope - (outside - wall)),
        (outside - wall, floor), (0, floor),
    ])  # fmt: skip
    return _with(body, _ridge(neck, pitch, shoulder + 0.6, height - 0.3))


@generator("Screw lid for a jar", "everyday")
def screw_lid(
    diameter: Mm = 50,
    wall: Mm = 2,
    top: Mm = 2,
    neck_height: Mm = 10,
    pitch: Mm = 4,
    clearance: Mm = 0.3,
    ribs: int = 24,
) -> Part:
    """Lid for a jar with the same sizes. It lies on its top, as it's printed. The ribs help to hold it, and
    stand out by 0.8 mm. Take more clearance if it turns hard."""
    positive(top=top, neck_height=neck_height)
    if ribs and not 3 <= ribs <= 60:
        raise ValueError("take 3 to 60 ribs, or 0 for none")
    inside = _neck(diameter, wall, pitch, clearance) + _DEPTH * pitch + clearance
    height = top + neck_height - 0.5  # its top closes the neck before its rim meets the shoulder
    body = cyl(diameter, height)
    for n in range(ribs):
        turn = radians(360 / ribs * n)
        body = solid(
            body + cyl(2, height, (diameter / 2 - 0.2) * cos(turn), (diameter / 2 - 0.2) * sin(turn))
        )
    body = solid(body - cyl(2 * inside, height, z=top))
    return _with(body, _ridge(inside, pitch, top + 0.3, height - 0.3, inward=True))


def _screw(diameter: float, pitch: float) -> None:
    if not 1.5 <= pitch <= 10:
        raise ValueError("the pitch goes from 1.5 to 10 mm; finer threads don't print well")
    if diameter < 5 * pitch * _DEPTH + 3:
        raise ValueError("the diameter is too small for this pitch")


def _hexagon(across: float, height: float) -> Part:
    return solid(extrude(RegularPolygon(across / 2, 6, major_radius=False), amount=height))


@generator("Large screw to print", "everyday")
def big_screw(
    diameter: Mm = 16, length: Mm = 30, pitch: Mm = 3, head_width: Mm = 24, head_height: Mm = 8
) -> Part:
    """Screw with a real thread, standing on its six-sided head. It fits a big_nut with the same diameter and
    pitch. Its thread points up. Real metal screws have other threads, so it fits only printed ones."""
    positive(length=length, head_height=head_height)
    _screw(diameter, pitch)
    if head_width < diameter + 2:
        raise ValueError("the head must be 2 mm wider than the thread")
    core = diameter - 2 * _DEPTH * pitch
    end = head_height + length
    body = solid(_hexagon(head_width, head_height) + _ring(
        [(0, 0), (core / 2, 0), (core / 2, end - 1), (core / 2 - 1, end), (0, end)]))  # fmt: skip
    return _with(body, _ridge(core / 2, pitch, head_height, end - 1))


@generator("Large nut to print", "everyday")
def big_nut(diameter: Mm = 16, height: Mm = 12, pitch: Mm = 3, width: Mm = 24, clearance: Mm = 0.3) -> Part:
    """Nut with a real thread for a big_screw of the same diameter and pitch. Take more clearance if it turns
    hard. To put this thread in a part of your own, make the nut and join it."""
    positive(height=height)
    _screw(diameter, pitch)
    _loose(clearance, pitch)
    hole = diameter + 2 * clearance
    if width < hole + 3:
        raise ValueError("the nut must be 3 mm wider than its hole")
    body = solid(_hexagon(width, height) - cyl(hole, height))
    return _with(body, _ridge(hole / 2, pitch, 0.1, height - 0.1, inward=True))
