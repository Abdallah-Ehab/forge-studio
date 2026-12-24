"""Taking the inside out of a finished shape, and its mirror image. All numbers are in mm."""

import numpy as np
from build123d import GeomType, Plane, Solid, mirror, offset
from build123d.topology import Face, Shape
from forge_core.errors import ValidationFailed
from forge_core.schemas import Hollow, Side

_FLAT = 1e-3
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


def _hollowed(shape: Shape, wall: float, faces: list[Face]) -> Shape | None:
    try:
        solid = shape.solids()[0]
        if faces:
            out = offset(solid, -wall, openings=faces)
        else:
            inner = offset(solid, -wall)
            out = solid - inner  # pyright: ignore[reportOperatorIssue]
        solids = out.solids()
    except Exception:  # OpenCascade raises many types when there is no room
        return None
    if len(solids) != 1 or not solids[0].is_valid:
        return None
    before, after = shape.bounding_box(), solids[0].bounding_box()
    grown = np.abs(np.array([*before.min, *before.max]) - np.array([*after.min, *after.max])).max()
    if grown > 0.01 or not 0 < solids[0].volume < solid.volume * (1 - 1e-6):
        return None
    return solids[0]


def hollow_out(shape: Shape, how: Hollow | None) -> Shape:
    """The shape with only its walls left, and open at the sides that were chosen."""
    if how is None:
        return shape
    if len(shape.solids()) != 1:
        raise ValidationFailed("only a part in one piece can be hollowed out")
    wall = how.wall.m_as("mm")
    faces: list[Face] = []
    for side in how.open:
        found = _open_faces(shape, side)
        if not found:
            raise ValidationFailed(f"there is no flat face at the {_NAMES[side]} of the part to open")
        faces += found
    done = _hollowed(shape, wall, faces)
    if done is not None:
        return done
    smaller = (float(f"{wall * f:.2g}") for f in (0.8, 0.6, 0.4, 0.2))
    fits = next((w for w in smaller if w >= 0.4 and _hollowed(shape, w, faces)), None)
    hint = f"; {fits:g} mm works" if fits else ". Its shape may be too fine or too complicated"
    raise ValidationFailed(f"the part can't be hollowed out with walls of {wall:g} mm{hint}")


def mirrored(shape: Shape) -> Shape:
    """Its mirror image: what was at +x is at -x."""
    out = mirror(shape, about=Plane.YZ)
    solids = out.solids()
    return Solid(solids[0].wrapped) if len(solids) == 1 else out
