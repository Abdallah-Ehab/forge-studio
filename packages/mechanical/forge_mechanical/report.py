"""Structured geometric facts, for models that can't look at a render."""

from collections import defaultdict
from typing import Any, Literal

import numpy as np
from build123d import GeomType, Plane, mirror
from build123d.topology import Shape
from forge_core.schemas import BoundingBox, Model, Vec3
from forge_core.units import Quantity, QuantityVec3, q

from forge_mechanical.geometry import bounding_box, mm_vector


class Cylinder(Model):
    """A cylindrical surface: a hole (material outside) or a boss or shaft (material inside)."""

    kind: Literal["hole", "boss"]
    diameter: Quantity
    length: Quantity
    center: QuantityVec3
    axis: Vec3


class HoleGroup(Model):
    diameter: Quantity
    count: int
    axis: Vec3
    centers: list[QuantityVec3]


class GeometryReport(Model):
    bounding_box: BoundingBox
    size: QuantityVec3
    volume: Quantity
    surface_area: Quantity
    fill_ratio: float
    solid_count: int
    face_count: int
    is_valid: bool
    cylinders: list[Cylinder]
    hole_groups: list[HoleGroup]
    symmetric_about: list[Literal["x", "y", "z"]]
    summary: str


def cylinders_of(shape: Shape) -> list[Cylinder]:
    """Cylindrical faces. Faces that split one full cylinder are merged; partial fillets are left out."""
    groups: dict[tuple, list] = defaultdict(list)
    for face in shape.faces().filter_by(GeomType.CYLINDER):
        axis = face.axis_of_rotation
        radius = face.radius
        if axis is None or radius is None:
            continue
        d = np.array(tuple(axis.direction))
        d = d if d[np.argmax(np.abs(d))] > 0 else -d  # one sign per line
        p = np.array(tuple(axis.position))
        foot = p - d * (p @ d)  # the point of the axis closest to the origin
        points = np.array([tuple(v) for v in face.tessellate(0.1, 0.5)[0]]) @ d
        outward = np.array(tuple(face.normal_at(face.center())))
        surface = np.array(tuple(face.center())) - foot
        surface -= d * (surface @ d)
        kind = "boss" if outward @ surface > 0 else "hole"
        key = (kind, round(radius, 4), *np.round(d, 4), *np.round(foot, 3))
        groups[key].append((face.area, points.min(), points.max(), d, foot, radius))

    out = []
    for (kind, *_), faces in groups.items():
        low, high = min(f[1] for f in faces), max(f[2] for f in faces)
        _, _, _, d, foot, radius = faces[0]
        length = float(high - low)
        if length <= 0 or sum(f[0] for f in faces) < 0.5 * 2 * np.pi * radius * length:
            continue
        out.append(
            Cylinder(
                kind=kind,
                diameter=q(2 * radius, "mm"),
                length=q(length, "mm"),
                center=mm_vector(foot + d * (low + high) / 2),
                axis=[round(float(v), 6) + 0.0 for v in d],
            )
        )
    return sorted(out, key=lambda c: (c.kind, -c.diameter.value, c.center.value))


def _symmetry(shape: Shape) -> list[Literal["x", "y", "z"]]:
    """Axes whose mirror plane through the box centre maps the volume onto itself."""
    centre = shape.bounding_box().center()
    body: Any = shape  # mirror() accepts any shape, but its annotation doesn't
    volume = sum(s.volume for s in shape.solids())
    out: list[Literal["x", "y", "z"]] = []
    planes: list[tuple[Literal["x", "y", "z"], Plane]] = [("x", Plane.YZ), ("y", Plane.XZ), ("z", Plane.XY)]
    for name, plane in planes:
        twin = mirror(body, about=Plane(centre, x_dir=plane.x_dir, z_dir=plane.z_dir))
        common = shape & twin
        if common and abs(sum(s.volume for s in common.solids()) - volume) < 1e-4 * volume:
            out.append(name)
    return out


def geometry_report(shape: Shape) -> GeometryReport:
    box = bounding_box(shape)
    size = np.array(box.max.value) - np.array(box.min.value)
    volume = float(sum(s.volume for s in shape.solids()))
    cylinders = cylinders_of(shape)

    groups: dict[tuple, list[Cylinder]] = defaultdict(list)
    for c in cylinders:
        if c.kind == "hole":
            groups[round(c.diameter.value, 3), *c.axis].append(c)
    holes = [
        HoleGroup(diameter=g[0].diameter, count=len(g), axis=g[0].axis, centers=[c.center for c in g])
        for g in groups.values()
    ]
    symmetric = _symmetry(shape) if len(shape.faces()) <= 200 else []
    parts = [f"{size[0]:.2f} x {size[1]:.2f} x {size[2]:.2f} mm (X x Y x Z)"]
    parts += [
        f"{h.count} hole(s) of diameter {h.diameter.value:.2f} mm along {axis_name(h.axis)}" for h in holes
    ]
    parts += [
        f"boss, diameter {c.diameter.value:.2f} mm, length {c.length.value:.2f} mm along {axis_name(c.axis)}"
        for c in cylinders
        if c.kind == "boss"
    ][:6]
    return GeometryReport(
        bounding_box=box,
        size=mm_vector(size),
        volume=q(volume, "mm^3"),
        surface_area=q(float(shape.area), "mm^2"),
        fill_ratio=round(volume / float(size.prod()), 4),
        solid_count=len(shape.solids()),
        face_count=len(shape.faces()),
        is_valid=bool(shape.is_valid),
        cylinders=cylinders[:60],
        hole_groups=holes,
        symmetric_about=symmetric,
        summary="; ".join(parts),
    )


def axis_name(axis: list[float]) -> str:
    for name, v in zip("XYZ", axis, strict=True):
        if abs(v) > 0.9999:
            return name
    return "(" + ", ".join(f"{v:.3f}" for v in axis) + ")"
