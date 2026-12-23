"""Exact measurements of the assembled CAD: sizes, holes, distances and gaps, in assembly coordinates."""

from collections.abc import Mapping
from typing import Annotated, Literal

import numpy as np
from build123d import GeomType, Vertex
from build123d.topology import Face, Shape
from forge_core.errors import NotFound, ValidationFailed
from forge_core.schemas import Assembly, Id, Model, Part
from forge_core.units import Length, LengthVec3, Quantity, q
from pydantic import Field

from forge_mechanical.assembly import assembly_mass, pose, resolve_positions, sweep_positions
from forge_mechanical.geometry import bounding_box, placed
from forge_mechanical.report import Cylinder, cylinders_of

SWEEP_STEPS = 19
_NEAR = 0.5  # mm between a face and the point that names it


class SizeMeasure(Model):
    """Outside size along an axis, with every joint at home."""

    kind: Literal["size"]
    axis: Literal["x", "y", "z"]
    instances: list[Id] | None = Field(default=None, description="Left out: the whole assembly")
    without: list[Id] = Field(default_factory=list, description="Instances to leave out, such as a crown")


class DiameterMeasure(Model):
    """Diameter of a hole, or of a round outside such as a shaft."""

    kind: Literal["diameter"]
    instance: Id
    surface: Literal["hole", "outside"]
    near: LengthVec3 | None = Field(default=None, description="Its centre, if the part has several")
    roughly: Length | None = Field(default=None, description="Its expected diameter, if the centre is shared")


class FaceDistanceMeasure(Model):
    """Distance between two parallel flat faces, each named by a point inside it."""

    kind: Literal["face_distance"]
    instance_a: Id
    point_a: LengthVec3
    instance_b: Id
    point_b: LengthVec3


class GapMeasure(Model):
    """Shortest distance between two instances, over every position of the joints that is checked."""

    kind: Literal["gap"]
    instance_a: Id
    instance_b: Id


class MassMeasure(Model):
    """Mass from the volume and the nominal density, or the known mass of a part."""

    kind: Literal["mass"]
    instances: list[Id] | None = Field(default=None, description="Left out: the whole assembly")
    without: list[Id] = Field(default_factory=list)


Measure = Annotated[
    SizeMeasure | DiameterMeasure | FaceDistanceMeasure | GapMeasure | MassMeasure,
    Field(discriminator="kind"),
]


def _chosen(assembly: Assembly, instances: list[Id] | None, without: list[Id]) -> tuple[list[Id], str]:
    """The instances meant, and in words. What was left out is always said, as it can hide a problem."""
    known = [i.id for i in assembly.instances]
    if unknown := sorted({*(instances or []), *without} - set(known)):
        raise NotFound(f"no instance {', '.join(unknown)}", {"known": known})
    ids = [i for i in (known if instances is None else dict.fromkeys(instances)) if i not in without]
    if not ids:
        raise ValidationFailed("nothing is left to measure")
    words = "the whole assembly" if instances is None else ", ".join(ids)
    return ids, words + (f" without {', '.join(without)}" if without else "")


def _point(v: Quantity | LengthVec3) -> str:
    return "(" + ", ".join(f"{x:g}" for x in v.m_as("mm")) + ") mm"  # pyright: ignore[reportGeneralTypeIssues]


class Measurer:
    """Measures one assembly. Shapes at home are placed once."""

    def __init__(self, assembly: Assembly, parts: Mapping[str, Part], shapes: Mapping[str, Shape]) -> None:
        self.assembly, self.parts, self.shapes = assembly, parts, shapes
        self._part_of = {i.id: i.part_id for i in assembly.instances}
        self._home = pose(assembly)
        self._placed: dict[str, Shape] = {}

    def _at_home(self, instance: str) -> Shape:
        if instance not in self._part_of:
            raise NotFound(f"no instance {instance!r}", {"known": sorted(self._part_of)})
        if instance not in self._placed:
            self._placed[instance] = placed(self.shapes[self._part_of[instance]], self._home[instance])
        return self._placed[instance]

    def measure(self, m: Measure) -> tuple[Quantity, str, list[Id]]:
        """(the value, what was measured in words, the instances concerned)."""
        match m:
            case SizeMeasure():
                return self._size(m)
            case DiameterMeasure():
                return self._diameter(m)
            case FaceDistanceMeasure():
                return self._faces(m)
            case GapMeasure():
                return self._gap(m)
            case MassMeasure():
                return self._mass(m)

    def _size(self, m: SizeMeasure) -> tuple[Quantity, str, list[Id]]:
        ids, words = _chosen(self.assembly, m.instances, m.without)
        n = "xyz".index(m.axis)
        boxes = [bounding_box(self._at_home(i)) for i in ids]
        size = max(b.max.m_as("mm")[n] for b in boxes) - min(b.min.m_as("mm")[n] for b in boxes)
        return q(round(size, 6), "mm"), f"size of {words} along {m.axis}", ids

    def _diameter(self, m: DiameterMeasure) -> tuple[Quantity, str, list[Id]]:
        wanted = "hole" if m.surface == "hole" else "boss"
        found = [c for c in cylinders_of(self._at_home(m.instance)) if c.kind == wanted]
        listed = {"found": [f"{c.diameter.value:g} mm at {_point(c.center)}" for c in found[:40]]}
        name = "hole" if m.surface == "hole" else "round outside"
        if not found:
            raise ValidationFailed(f"{m.instance} has no {name}")
        if m.near is not None:
            to = np.array(m.near.m_as("mm"))

            def away(c: Cylinder) -> float:
                return float(np.linalg.norm(np.array(c.center.m_as("mm")) - to))

            closest = min(away(c) for c in found)
            found = [c for c in found if away(c) <= closest + 0.01]
        if m.roughly is not None:
            about = m.roughly.m_as("mm")
            closest = min(abs(c.diameter.m_as("mm") - about) for c in found)
            found = [c for c in found if abs(c.diameter.m_as("mm") - about) <= closest + 1e-6]
        if len({round(c.diameter.value, 4) for c in found}) > 1:
            raise ValidationFailed(f"{m.instance} has several; say which with near or roughly", listed)
        one = found[0]
        where = f" at {_point(one.center)}" if len(found) == 1 else f", {len(found)} alike"
        return one.diameter, f"diameter of a {name} of {m.instance}{where}", [m.instance]

    def _face(self, instance: Id, point: LengthVec3) -> tuple[Face, np.ndarray]:
        where = Vertex(*point.m_as("mm"))
        flat = [(float(f.distance_to(where)), f) for f in self._at_home(instance).faces()
                if f.geom_type == GeomType.PLANE]  # fmt: skip
        if not flat:
            raise ValidationFailed(f"{instance} has no flat face")
        closest = min(d for d, _ in flat)
        if closest > _NEAR:
            raise ValidationFailed(
                f"no flat face of {instance} at {_point(point)}; the nearest is {closest:.2f} mm away"
            )
        near = [f for d, f in flat if d <= closest + 1e-4]
        normals = [np.array(tuple(f.normal_at(f.center()))) for f in near]
        if any(abs(float(n @ normals[0])) < 1 - 1e-6 for n in normals):
            raise ValidationFailed(
                f"{_point(point)} is on an edge of {instance}; give a point inside the face"
            )
        return near[0], normals[0]

    def _faces(self, m: FaceDistanceMeasure) -> tuple[Quantity, str, list[Id]]:
        (a, normal), (b, other) = self._face(m.instance_a, m.point_a), self._face(m.instance_b, m.point_b)
        if abs(float(normal @ other)) < 1 - 1e-6:
            raise ValidationFailed("those two faces aren't parallel, so they have no single distance")
        distance = abs(float(normal @ (np.array(tuple(a.center())) - np.array(tuple(b.center())))))
        words = (
            f"distance between the flat faces of {m.instance_a} at {_point(m.point_a)} "
            f"and {m.instance_b} at {_point(m.point_b)}"
        )
        return q(round(distance, 6), "mm"), words, list(dict.fromkeys([m.instance_a, m.instance_b]))

    def _gap(self, m: GapMeasure) -> tuple[Quantity, str, list[Id]]:
        a, b = m.instance_a, m.instance_b
        if a == b:
            raise ValidationFailed("a gap needs two different instances")
        for i in (a, b):
            self._at_home(i)
        poses = sweep_positions(self.assembly, SWEEP_STEPS)
        smallest, seen = float("inf"), set()
        for positions in poses:
            at = pose(self.assembly, resolve_positions(self.assembly, positions))
            relative = np.round(np.linalg.inv(at[a]) @ at[b], 6) + 0.0
            if relative.tobytes() in seen:
                continue
            seen.add(relative.tobytes())
            one, two = (placed(self.shapes[self._part_of[i]], at[i]) for i in (a, b))
            smallest = min(smallest, float(one.distance_to(two)))
        moved = f", smallest of {len(seen)} positions" if len(seen) > 1 else ""
        return q(round(smallest, 6), "mm"), f"gap between {a} and {b}{moved}", [a, b]

    def _mass(self, m: MassMeasure) -> tuple[Quantity, str, list[Id]]:
        ids, words = _chosen(self.assembly, m.instances, m.without)
        only = Assembly(instances=[i for i in self.assembly.instances if i.id in ids])
        return assembly_mass(only, self.parts).mass, f"mass of {words}", ids
