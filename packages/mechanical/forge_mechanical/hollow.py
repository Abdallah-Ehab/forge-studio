"""Taking the inside out of a finished shape, and its mirror image. All numbers are in mm."""

from collections.abc import Sequence
from time import monotonic
from typing import Any

import numpy as np
from build123d import Compound, GeomType, Plane, Solid, Vector, mirror, offset
from build123d.topology import Face, Shape
from forge_core.errors import ValidationFailed
from forge_core.schemas import Hollow, Side

_FLAT = 1e-3
_QUICK_S = 1.5
MOST_FACES = 60
_NAMES: dict[Side, str] = {
    "+x": "right", "-x": "left", "+y": "back", "-y": "front", "+z": "top", "-z": "bottom",
}  # fmt: skip


def _open_faces(shape: Shape, side: Side) -> list[Face]:
    """The flat faces at the very end of the shape on this side."""
    k, sign = "xyz".index(side[1]), 1 if side[0] == "+" else -1
    box = shape.bounding_box()
    end = tuple(box.max if sign > 0 else box.min)[k]
    out = []
    for face in shape.faces():
        if face.geom_type != GeomType.PLANE:
            continue
        if (
            sign * tuple(face.normal_at(face.center()))[k] > 1 - 1e-6
            and abs(tuple(face.center())[k] - end) < _FLAT
        ):
            out.append(face)
    return out


def _is_open(cavity: Shape, shape: Shape, side: Side) -> bool:
    k = "xyz".index(side[1])
    ends = [
        tuple(b.max if side[0] == "+" else b.min)[k] for b in (cavity.bounding_box(), shape.bounding_box())
    ]
    return abs(ends[0] - ends[1]) < 0.01


def _far_enough(cavity: Shape, faces: list[Face], wall: float) -> bool:
    """Whether the wall is really as thick as that. In a part that is thinner than two walls, the inside of
    one wall ends up in or behind the other one, and OpenCascade doesn't mind."""
    return cavity.distance_to(Compound(children=[Face(f.wrapped) for f in faces])) > wall - 0.01


def _with_openings(solid: Solid, wall: float, sides: Sequence[Side], open_faces: list[Face]) -> Shape:
    out = offset(solid, -wall, openings=open_faces)
    cavity = solid - out  # pyright: ignore[reportOperatorIssue]
    closed = [f for f in solid.faces() if not any(f.is_same(o) for o in open_faces)]
    if not all(_is_open(cavity, solid, s) for s in sides) or not _far_enough(cavity, closed, wall):
        raise ValueError("it isn't open, or the walls are too thin")
    return out


def _with_shafts(solid: Solid, wall: float, sides: Sequence[Side]) -> Shape:
    """Hollow it out closed, and then open it from the inside. OpenCascade can't leave out a face that goes
    over into its neighbours smoothly, as where edges are rounded."""
    inner = offset(solid, -wall)
    if not _far_enough(inner, list(solid.faces()), wall):
        raise ValueError("the walls are too thin")
    out = solid - inner  # pyright: ignore[reportOperatorIssue]
    for side in sides:
        faces = _open_faces(inner, side)
        if not faces:
            raise ValueError("the inside has no flat face here")
        k = "xyz".index(side[1])
        way = [0.0, 0.0, 0.0]
        way[k] = 1.0 if side[0] == "+" else -1.0
        for face in faces:
            out = out - Solid.extrude(face, Vector(*way) * (wall + 1))
    return out


def _hollowed(shape: Shape, wall: float, sides: Sequence[Side], open_faces: list[Face]) -> Shape | None:
    solid = shape.solids()[0]
    ways = [lambda: _with_shafts(solid, wall, sides)]
    if sides:
        ways.insert(0, lambda: _with_openings(solid, wall, sides, open_faces))
    for way in ways:
        try:
            solids = way().solids()
        except Exception:  # OpenCascade raises many types when there is no room
            continue
        if len(solids) != 1 or not solids[0].is_valid:
            continue
        before, after = shape.bounding_box(), solids[0].bounding_box()
        grown = np.abs(np.array([*before.min, *before.max]) - np.array([*after.min, *after.max])).max()
        if grown < 0.01 and 0 < solids[0].volume < solid.volume * (1 - 1e-6):
            return solids[0]
    return None


def hollow_out(shape: Shape, how: Hollow | None) -> Shape:
    """The shape with only its walls left, and open at the sides that were chosen."""
    if how is None:
        return shape
    if len(shape.solids()) != 1:
        raise ValidationFailed("only a part in one piece can be hollowed out")
    if (count := len(shape.faces())) > MOST_FACES:  # it would take minutes, and nothing can stop it
        raise ValidationFailed(
            f"the part has {count} faces, and at most {MOST_FACES} can be hollowed out. Hollow it out before "
            "letters, teeth or a thread are added"
        )
    wall = how.wall.m_as("mm")
    faces: list[Face] = []
    for side in how.open:
        found = _open_faces(shape, side)
        if not found:
            raise ValidationFailed(f"there is no flat face at the {_NAMES[side]} of the part to open")
        faces += found
    began = monotonic()
    done = _hollowed(shape, wall, how.open, faces)
    if done is not None:
        return done
    fits = None
    if monotonic() - began < _QUICK_S:
        smaller = (float(f"{wall * f:.2g}") for f in (0.8, 0.6, 0.4, 0.2))
        fits = next((w for w in smaller if w >= 0.4 and _hollowed(shape, w, how.open, faces)), None)
    hint = f"; {fits:g} mm works" if fits else ". It may be too thin already, or too complicated"
    raise ValidationFailed(f"the part can't be hollowed out with walls of {wall:g} mm{hint}")


def mirrored(shape: Shape) -> Shape:
    """Its mirror image: what was at +x is at -x."""
    body: Any = shape
    out = mirror(body, about=Plane.YZ)
    solids = out.solids()
    return Solid(solids[0].wrapped) if len(solids) == 1 else out
