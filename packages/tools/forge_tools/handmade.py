"""Changing the shape of a part with the mouse: drilling holes and filling them again. Agents write scripts,
but they can use these tools too."""

import uuid

import numpy as np
from forge_core.errors import NotFound, ValidationFailed
from forge_core.schemas import Id, Model, PartHole, Stage
from forge_core.units import Length, LengthVec3
from forge_mechanical.geometry import mm_vector
from forge_mechanical.spot import surface_spot
from pydantic import Field

from forge_tools.fastenings import BY_HAND, set_cuts
from forge_tools.mechanical import part_shape
from forge_tools.registry import ToolContext, tool

_BEYOND_MM = 0.5  # a hole through starts and ends a little outside, so that no skin is left


class HoleOut(Model):
    part_id: Id
    hole_id: Id = Field(description="For cad_fill_hole")
    through: bool


class DrillIn(Model):
    part_id: Id
    point: LengthVec3 = Field(description="The middle of the hole on a flat face, in the part's coordinates")
    diameter: Length
    depth: Length | None = Field(default=None, description="Left out: right through")


@tool(
    name="cad_drill_hole",
    title="Drill a hole",
    read_only=False,
    destructive=False,
    stage=Stage.MECH_DESIGN,
    long_running=True,
)
def cad_drill_hole(ctx: ToolContext, inp: DrillIn) -> HoleOut:
    """Drill a round hole into a flat face, straight in, right through or to a depth. It's cut again whenever
    the part is made anew. If the part is used several times, all of them get it. For screws that join two
    parts, fasten_parts makes the matching holes and checks them."""
    store = ctx.project
    wide = inp.diameter.m_as("mm")
    if not 0.2 <= wide <= 1000 or (inp.depth and inp.depth.value <= 0):
        raise ValidationFailed("the hole needs a diameter from 0.2 mm, and a depth above 0")
    with store.lock("parts"):
        part = store.load_part(inp.part_id)
        found = surface_spot(part_shape(store, part.id), np.array(inp.point.m_as("mm")))
        if found.kind != "flat":
            raise ValidationFailed("holes can only be drilled into a flat face")
        behind = found.thickness or 0.0
        deep = inp.depth.m_as("mm") if inp.depth else behind + _BEYOND_MM
        through = deep >= behind
        hole = PartHole(
            fastening=f"{BY_HAND}{uuid.uuid4().hex[:8]}",
            diameter=inp.diameter,
            start=mm_vector(np.round(found.point + found.normal * _BEYOND_MM, 4)),
            end=mm_vector(np.round(found.point - found.normal * deep, 4)),
        )
        set_cuts(ctx, part.id, [*part.holes, hole], part.snaps)
    return HoleOut(part_id=part.id, hole_id=hole.fastening, through=through)


class FillIn(Model):
    part_id: Id
    hole_id: Id = Field(description="The `joint` that cad_describe_point gives for a hole drilled by hand")


@tool(
    name="cad_fill_hole",
    title="Fill a hole again",
    read_only=False,
    destructive=True,
    stage=Stage.MECH_DESIGN,
    long_running=True,
)
def cad_fill_hole(ctx: ToolContext, inp: FillIn) -> HoleOut:
    """Take back a hole that cad_drill_hole made. Holes that belong to a joint go with fasten_remove, and
    those of the part's own script or generator are changed there."""
    store = ctx.project
    with store.lock("parts"):
        part = store.load_part(inp.part_id)
        drilled = [h.fastening for h in part.holes if h.fastening.startswith(BY_HAND)]
        if inp.hole_id not in drilled:
            raise NotFound(f"{inp.hole_id!r} isn't a hole that was drilled by hand", {"known": drilled})
        set_cuts(ctx, part.id, [h for h in part.holes if h.fastening != inp.hole_id], part.snaps)
    return HoleOut(part_id=part.id, hole_id=inp.hole_id, through=False)
