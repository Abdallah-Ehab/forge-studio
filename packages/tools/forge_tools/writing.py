"""Writing on a part: letters that are cut into a face, or stand out of it."""

from typing import Annotated

import numpy as np
from forge_core.errors import ForgeError, NotFound, ValidationFailed
from forge_core.schemas import Id, Model, Params, PartInstance, Stage
from forge_core.units import Length, LengthVec3, Quantity, q
from forge_mechanical.geometry import from_matrix, placed, to_matrix
from forge_mechanical.library import generate
from forge_mechanical.spot import surface_spot
from pydantic import Field

from forge_tools.combining import CombineIn, cad_combine_parts
from forge_tools.mechanical import (
    PartSource,
    RemoveIn,
    assembly_add_part,
    assembly_remove,
    build_part,
    free_id,
    part_shape,
)
from forge_tools.registry import ToolContext, tool

_BEYOND_MM = 0.2  # letters begin a little in the material, or end a little outside, so that no skin is left
_BACK_MM = 0.4  # the least that is left behind engraved letters


class WriteIn(Model):
    instance_id: Id
    point: LengthVec3 = Field(description="The middle of the text on a flat face, in the part's coordinates")
    text: Annotated[str, Field(min_length=1, max_length=60)]
    size: Length = Field(default_factory=lambda: q(8, "mm"), description="Height of a capital H")
    depth: Length = Field(
        default_factory=lambda: q(0.8, "mm"), description="How deep they go in, or how far they stand out"
    )
    raised: bool = Field(default=False, description="Letters that stand out, instead of engraved ones")
    turn: Quantity = Field(
        default_factory=lambda: q(0, "deg"),
        description="To the left. At 0 the text stands upright on a wall, and reads along +X on a top face",
    )


class WriteOut(Model):
    instance_id: Id
    part_id: Id = Field(description="The part with the letters")
    letters: Id = Field(description="Only the letters. Change their text or size, and the part follows")
    letters_instance: Id = Field(description="For `second` of cad_take_apart")


def _upright(normal: np.ndarray, turn: float) -> np.ndarray:
    """Axes of the text in the assembly: along the line, upwards, and out of the face."""
    up = np.array([0.0, 1.0, 0.0]) if abs(normal[2]) > 0.99 else np.array([0.0, 0.0, 1.0])
    up = up - normal * (up @ normal)
    up /= np.linalg.norm(up)
    along = np.cross(up, normal)
    c, s = np.cos(turn), np.sin(turn)
    return np.column_stack([c * along + s * up, c * up - s * along, normal])


@tool(
    name="cad_write_on_part",
    title="Write on a part",
    read_only=False,
    destructive=False,
    stage=Stage.MECH_DESIGN,
    long_running=True,
)
def cad_write_on_part(ctx: ToolContext, inp: WriteIn) -> WriteOut:
    """Engrave a text into a flat face of a part, or let it stand out, such as a name on a lid or a scale next
    to a knob. The letters stay a part of their own with a text and a size, which the written one follows.
    cad_take_apart undoes it. For a plate of its own there is the generator name_plate."""
    store = ctx.project
    depth = inp.depth.m_as("mm")
    if not inp.turn.is_compatible("deg"):
        raise ValidationFailed("turn needs a unit such as deg")
    if not 0.2 <= depth <= 50:
        raise ValidationFailed("the letters can be 0.2 to 50 mm deep or high")
    with store.lock("parts"):
        assembly = store.load_assembly()
        instance = next((i for i in assembly.instances if i.id == inp.instance_id), None)
        if instance is None:
            raise NotFound(f"no part {inp.instance_id!r} in the assembly")
        part = store.load_part(instance.part_id)
        shape = part_shape(store, part.id)
        spot = surface_spot(shape, np.array(inp.point.m_as("mm")))
        if spot.kind != "flat":
            raise ValidationFailed("Forge can only write on a flat face")
        if not inp.raised and spot.thickness is not None and depth > spot.thickness - _BACK_MM:
            raise ValidationFailed(
                f"{part.name} is only {spot.thickness:.1f} mm thick here, so the letters can't go in by "
                f"{depth:g} mm. Make them less deep, or let them stand out"
            )
        parameters: Params = {"text": inp.text, "size": inp.size, "height": q(depth + _BEYOND_MM, "mm")}
        letters, parameters = generate("letters", parameters)

        home = to_matrix(instance.transform)
        axes = _upright(home[:3, :3] @ spot.normal, inp.turn.m_as("rad"))
        pose = np.eye(4)
        pose[:3, :3] = home[:3, :3].T @ axes
        pose[:3, 3] = spot.point - spot.normal * (_BEYOND_MM if inp.raised else depth)
        # Every letter must lie on the face with all of it. This is tried before anything is saved.
        here = placed(letters, pose)
        whole = float(sum(s.volume for s in here.solids()))
        common = here & shape
        inside = float(sum(s.volume for s in common.solids())) if common else 0.0
        share = (_BEYOND_MM if inp.raised else depth) / (depth + _BEYOND_MM)
        if abs(inside - whole * share) > 0.002 * whole:
            wide = letters.bounding_box().size
            raise ValidationFailed(
                f"the text is {wide.X:.0f} x {wide.Y:.0f} mm and doesn't fit on the face here. Make it "
                "smaller or shorter, or choose another place"
            )
        ctx.check_cancelled()

        parts = {p.id for p in store.list_parts()}
        number, part_id = 1, "letters"
        while part_id in parts:
            number += 1
            part_id = f"letters-{number}"
        source = PartSource(generator="letters", parameters=parameters, material=part.material)
        made = build_part(ctx, part_id, "Letters", source, None).part
        ctx.emit("cad.part_created", made)
        name = free_id(assembly, part_id)
        assembly_add_part(ctx, PartInstance(id=name, part_id=part_id, transform=from_matrix(home @ pose)))
    try:  # this has the same lock, which can't be taken twice
        way = "join" if inp.raised else "cut"
        out = cad_combine_parts(ctx, CombineIn(first=instance.id, second=name, way=way, name=part.name))
    except ForgeError:
        assembly_remove(ctx, RemoveIn(kind="instance", id=name))
        raise
    return WriteOut(instance_id=instance.id, part_id=out.part.id, letters=part_id, letters_instance=name)
