"""What is at one point of a part's surface, in words and numbers."""

from dataclasses import dataclass
from typing import Literal

import numpy as np
from build123d import Axis, GeomType, Vector, Vertex
from build123d.topology import Face, Shape
from forge_core.errors import ValidationFailed

from forge_mechanical.report import Cylinder, cylinders_of

_NEAR = 0.5  # mm; the browser points at triangles, which lie up to 0.05 mm beside a curved face
SpotKind = Literal["flat", "hole", "round", "rounded_edge", "curved"]


@dataclass(frozen=True)
class SurfaceSpot:
    """All in mm and in the coordinates of the part."""

    kind: SpotKind
    text: str
    point: np.ndarray  # moved onto the exact surface
    normal: np.ndarray  # out of the material
    diameter: float | None = None
    thickness: float | None = None  # material straight behind the point, for a flat face


def _number(v: float) -> str:
    return f"{round(v, 2):g} mm"


def _behind(shape: Shape, point: np.ndarray, normal: np.ndarray) -> float | None:
    """How far it is through the material, straight in."""
    inside = shape.intersect(Axis(Vector(*point), Vector(*-normal)))
    ends = inside.vertices() if inside else []
    depths = [float((np.array(tuple(v)) - point) @ -normal) for v in ends]
    return min((d for d in depths if d > 1e-3), default=None)


def _whole(shape: Shape, face: Face, kind: str, point: np.ndarray) -> Cylinder | None:
    """The full hole or shaft that a face belongs to. None for a rounded edge."""
    for c in cylinders_of(shape):
        d, middle = np.array(c.axis), np.array(c.center.m_as("mm"))
        away = point - middle
        along = float(away @ d)
        radius = float(np.linalg.norm(away - d * along))
        if (
            c.kind == kind
            and abs(c.diameter.m_as("mm") - 2 * (face.radius or 0)) < 1e-3
            and abs(radius - c.diameter.m_as("mm") / 2) < 0.01
            and abs(along) <= c.length.m_as("mm") / 2 + 0.01
        ):
            return c
    return None


def surface_spot(shape: Shape, at: np.ndarray) -> SurfaceSpot:
    """The face at a point. Refuses a point that isn't on the surface."""
    where = Vertex(*(float(v) for v in at))
    face = min(shape.faces(), key=lambda f: float(f.distance_to(where)))
    distance, on_face, _ = face.distance_to_with_closest_points(where)
    if distance > _NEAR:
        raise ValidationFailed(f"there is no surface at this point; the nearest is {distance:.2f} mm away")
    point = np.array(tuple(on_face))
    normal = np.array(tuple(face.normal_at(Vector(*point))))
    if face.geom_type == GeomType.PLANE:
        thickness = _behind(shape, point, normal)
        text = "flat face" + (f", {_number(thickness)} of material behind it" if thickness else "")
        return SurfaceSpot("flat", text, point, normal, thickness=thickness)
    axis = face.axis_of_rotation
    if face.geom_type != GeomType.CYLINDER or face.radius is None or axis is None:
        return SurfaceSpot("curved", "curved face", point, normal)
    d = np.array(tuple(axis.direction))
    out = point - np.array(tuple(axis.position))
    out -= d * (out @ d)
    inside = float(normal @ out) < 0
    diameter = 2 * float(face.radius)
    if whole := _whole(shape, face, "hole" if inside else "boss", point):
        length = _number(whole.length.m_as("mm"))
        if inside:
            text = f"hole, {_number(diameter)} wide and {length} long"
        else:
            text = f"round outside, {_number(diameter)} wide and {length} long"
        return SurfaceSpot("hole" if inside else "round", text, point, normal, diameter)
    text = f"rounded {'inside' if inside else 'outside'} corner, radius {_number(diameter / 2)}"
    return SurfaceSpot("rounded_edge", text, point, normal, diameter)
