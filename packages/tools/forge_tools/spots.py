"""Pointing at a part: what the user or the agent means by "here"."""

import numpy as np
from build123d import Vertex
from forge_core.errors import NotFound, ValidationFailed
from forge_core.schemas import Id, Model, Part, PartHole, Spot
from forge_core.store import ProjectStore
from forge_core.units import LengthVec3, q
from forge_mechanical.geometry import mm_vector
from forge_mechanical.snaps import snap_solid
from forge_mechanical.spot import SurfaceSpot, surface_spot
from pydantic import Field

from forge_tools.fastenings import BY_HAND
from forge_tools.mechanical import part_shape
from forge_tools.registry import ToolContext, tool


class SpotIn(Model):
    part_id: Id
    instance_id: Id | None = Field(default=None, description="Which one, if the part is used several times")
    point: LengthVec3 = Field(description="On the surface, in the coordinates of the part")


def _joint_of(part: Part, found: SurfaceSpot) -> str | None:
    """The joint that made this hole, hook or slot."""

    def on(hole: PartHole) -> bool:
        a, b = np.array(hole.start.m_as("mm")), np.array(hole.end.m_as("mm"))
        d = (b - a) / np.linalg.norm(b - a)
        away = found.point - a
        radius = np.linalg.norm(away - d * (away @ d))
        return bool(abs(radius - hole.diameter.m_as("mm") / 2) < 0.01)

    if found.kind == "hole":
        return next((h.fastening for h in part.holes if on(h)), None)
    point = Vertex(*(float(v) for v in found.point))
    # Hooks and slots of snap-fits.
    return next(
        (s.fastening for s in part.snaps if min(f.distance_to(point) for f in snap_solid(s).faces()) < 0.01),
        None,
    )


def _made_by(joint: str | None) -> str:
    if joint is None:
        return ""
    return ", drilled by hand" if joint.startswith(BY_HAND) else f", made for the joint {joint}"


def find_spot(store: ProjectStore, inp: SpotIn) -> Spot:
    part = store.load_part(inp.part_id)
    if inp.instance_id is not None:
        used = {i.id: i.part_id for i in store.load_assembly().instances}
        if inp.instance_id not in used:
            raise NotFound(f"no instance {inp.instance_id!r}", {"known": sorted(used)})
        if used[inp.instance_id] != part.id:
            raise ValidationFailed(f"{inp.instance_id} is not a {part.id}")
    found = surface_spot(part_shape(store, part.id), np.array(inp.point.m_as("mm")))
    joint = _joint_of(part, found)
    return Spot(
        part_id=part.id,
        instance_id=inp.instance_id,
        part_name=part.name,
        kind=found.kind,
        description=found.text + _made_by(joint),
        point=mm_vector(np.round(found.point, 3) + 0.0),
        normal=[round(float(v), 4) + 0.0 for v in found.normal],
        diameter=q(round(found.diameter, 4), "mm") if found.diameter else None,
        thickness=q(round(found.thickness, 4), "mm") if found.thickness else None,
        joint=joint,
    )


class SpotOut(Model):
    spot: Spot


@tool(
    name="cad_describe_point",
    title="Describe a point",
    read_only=True,
    destructive=False,
    recorded=False,
)
def cad_describe_point(ctx: ToolContext, inp: SpotIn) -> SpotOut:
    """Say what is at a point on a part's surface: a flat face with the thickness of the material behind
    it, a hole or a round outside with its diameter, or a rounded corner with its radius. Also names the
    joint that made a hole, hook or slot. Everything is in the coordinates of the part. For a point that
    the user showed, read message_list, which already has this."""
    return SpotOut(spot=find_spot(ctx.project, inp))
