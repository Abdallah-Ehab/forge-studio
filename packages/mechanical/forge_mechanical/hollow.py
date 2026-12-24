"""Taking the inside out of a finished shape, and its mirror image. All numbers are in mm."""

import json
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path
from time import monotonic
from typing import Any

import numpy as np
from build123d import Compound, GeomType, Plane, Solid, Vector, mirror, offset
from build123d.topology import Face, Shape
from forge_core.errors import ValidationFailed
from forge_core.schemas import Hollow, Side

from forge_mechanical.geometry import load_shape, save_shape

_FLAT = 1e-3
_QUICK_S = 1.5
MOST_FACES = 60
LONGEST_S = 25
# These take well under a second and are worked out here. A thread or many teeth can take minutes.
_FEW_FACES = 14
_SIMPLE = (GeomType.PLANE, GeomType.CYLINDER)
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
        k, end = "xyz".index(side[1]), "max" if side[0] == "+" else "min"
        ends = [tuple(getattr(s.bounding_box(), end))[k] for s in (inner, solid)]
        if not faces or abs(ends[0] - ends[1]) > wall + 0.01:  # as under the neck of a jar
            raise ValueError("the inside doesn't reach this side with a flat face")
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


def _find(shape: Shape, wall: float, sides: Sequence[Side]) -> Shape | float | None:
    """The hollow shape, or else a thinner wall that works, if that is quickly known."""
    faces = [f for side in sides for f in _open_faces(shape, side)]
    began = monotonic()
    done = _hollowed(shape, wall, sides, faces)
    if done is not None or monotonic() - began > _QUICK_S:
        return done
    smaller = (float(f"{wall * f:.2g}") for f in (0.8, 0.6, 0.4, 0.2))
    return next((w for w in smaller if w >= 0.4 and _hollowed(shape, w, sides, faces)), None)


def _find_apart(shape: Shape, wall: float, sides: Sequence[Side]) -> Shape | float | None:
    """The same in a process of its own. OpenCascade can take minutes, lets nothing else run meanwhile and
    can't be stopped."""
    with tempfile.TemporaryDirectory(prefix="forge-hollow-") as folder:
        given, made = Path(folder, "given.brep"), Path(folder, "made.brep")
        save_shape(shape, given)
        command = [sys.executable, "-I", "-m", __name__, str(given), str(made), str(wall), *sides]
        try:
            run = subprocess.run(command, capture_output=True, text=True, timeout=LONGEST_S)
        except subprocess.TimeoutExpired:
            raise ValidationFailed(
                "the part is too complicated to hollow it out. Hollow it out before threads, teeth or "
                "rounded edges are added"
            ) from None
        if run.returncode:
            raise ValidationFailed("the part can't be hollowed out: the geometry kernel gave up")
        if made.exists():
            return load_shape(made).solids()[0]
        said = json.loads(run.stdout.splitlines()[-1])
        return float(said) if said is not None else None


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
    for side in how.open:
        if not _open_faces(shape, side):
            raise ValidationFailed(f"there is no flat face at the {_NAMES[side]} of the part to open")
    simple = count <= _FEW_FACES and all(f.geom_type in _SIMPLE for f in shape.faces())
    done = (_find if simple else _find_apart)(shape, wall, how.open)
    if isinstance(done, Shape):
        return done
    hint = f"; {done:g} mm works" if done else ". It may be too thin already, or too complicated"
    raise ValidationFailed(f"the part can't be hollowed out with walls of {wall:g} mm{hint}")


def mirrored(shape: Shape) -> Shape:
    """Its mirror image: what was at +x is at -x."""
    body: Any = shape
    out = mirror(body, about=Plane.YZ)
    solids = out.solids()
    return Solid(solids[0].wrapped) if len(solids) == 1 else out


def _main(given: str, made: str, wall: str, *sides: str) -> None:
    done = _find(load_shape(Path(given)), float(wall), [s for s in _NAMES if s in sides])
    if isinstance(done, Shape):
        save_shape(done, Path(made))
    else:
        print(json.dumps(done))


if __name__ == "__main__":
    _main(*sys.argv[1:])
