"""Placing a part several times: in a row, a grid or a circle."""

from math import cos, radians, sin
from typing import Annotated, Literal, Self

import numpy as np
from forge_core.errors import NotFound, ValidationFailed
from forge_core.schemas import Assembly, Id, Model, PartInstance, Stage
from forge_core.units import LengthVec3, Quantity, q
from forge_mechanical.assembly import validate_joints
from forge_mechanical.geometry import from_matrix, to_matrix
from pydantic import Field, model_validator

from forge_tools.mechanical import free_id
from forge_tools.registry import ToolContext, tool

MOST_COPIES = 200


class RepeatRow(Model):
    count: Annotated[int, Field(ge=1, le=MOST_COPIES)] = Field(description="With the part that is there")
    step: LengthVec3 = Field(description="From each one to the next, in assembly coordinates")


class RepeatCircle(Model):
    count: Annotated[int, Field(ge=2, le=MOST_COPIES)] = Field(description="With the part that is there")
    centre: LengthVec3 = Field(description="A point on the axis, in assembly coordinates")
    axis: Literal["x", "y", "z"] = "z"
    angle: Quantity = Field(
        default_factory=lambda: q(360, "deg"),
        description="360 deg spreads them evenly. A smaller one goes from the first to the last",
    )
    turn: bool = Field(default=True, description="Each one turns with the circle, as spokes do")


class RepeatPartIn(Model):
    instance_id: Id
    row: RepeatRow | None = None
    rows: RepeatRow | None = Field(default=None, description="Repeats the whole row, which makes a grid")
    circle: RepeatCircle | None = None

    @model_validator(mode="after")
    def _one_way(self) -> Self:
        if (self.row is None) == (self.circle is None) or (self.rows and not self.row):
            raise ValueError("give a row, a row and rows, or a circle")
        return self


class RepeatPartOut(Model):
    instances: list[Id] = Field(description="The new ones")


def _repeated(inp: RepeatPartIn, start: np.ndarray) -> list[np.ndarray]:
    """The poses of all of them, the first one included."""
    if inp.circle is None:
        assert inp.row is not None
        out = []
        for m in range(inp.rows.count if inp.rows else 1):
            for n in range(inp.row.count):
                pose = start.copy()
                pose[:3, 3] += n * np.array(inp.row.step.m_as("mm"))
                if inp.rows:
                    pose[:3, 3] += m * np.array(inp.rows.step.m_as("mm"))
                out.append(pose)
        return out
    c = inp.circle
    if not c.angle.is_compatible("deg"):
        raise ValidationFailed("the angle needs a unit such as deg")
    angle = c.angle.m_as("deg")
    if not 0 < abs(angle) <= 360:
        raise ValidationFailed("the angle goes up to 360 degrees")
    whole = abs(abs(angle) - 360) < 1e-6
    step = radians(angle / (c.count if whole else c.count - 1))
    k = "xyz".index(c.axis)
    middle = np.array(c.centre.m_as("mm"), dtype=float)
    a, b = (k + 1) % 3, (k + 2) % 3
    away = np.hypot(start[a, 3] - middle[a], start[b, 3] - middle[b])
    if away < 1e-6 and not c.turn:
        raise ValidationFailed("the part is at the centre of the circle; move it outwards first")
    out = []
    for n in range(c.count):
        turn = np.eye(4)
        turn[a, a] = turn[b, b] = cos(n * step)
        turn[b, a], turn[a, b] = sin(n * step), -sin(n * step)
        turn[:3, 3] = middle - turn[:3, :3] @ middle
        pose = turn @ start
        if not c.turn:
            pose[:3, :3] = start[:3, :3]
        out.append(pose)
    return out


@tool(
    name="assembly_repeat_part",
    title="Repeat part",
    read_only=False,
    destructive=False,
    stage=Stage.MECH_DESIGN,
)
def assembly_repeat_part(ctx: ToolContext, inp: RepeatPartIn) -> RepeatPartOut:
    """Place more instances of a part that is in the assembly, in a row, a grid or a circle, such as four legs
    or eight spokes. Each one is separate afterwards. To drill a ring of holes of any shape, repeat a part of
    that shape and cut all of them out with cad_combine_parts and `copies`."""
    with ctx.project.edit_assembly() as assembly:
        first = next((i for i in assembly.instances if i.id == inp.instance_id), None)
        if first is None:
            raise NotFound(f"no part {inp.instance_id!r} in the assembly")
        poses = _repeated(inp, to_matrix(first.transform))
        if len(poses) > MOST_COPIES:
            raise ValidationFailed(f"that would be {len(poses)} parts, and {MOST_COPIES} is the most")
        if len(poses) < 2:
            raise ValidationFailed("there must be two or more of them")
        close = [m for m in poses[1:] if np.allclose(m, poses[0], atol=1e-6)]
        if close:
            raise ValidationFailed("they would all be in the same place; give a step")
        new = []
        for m in poses[1:]:
            made = PartInstance(
                id=free_id(assembly, first.part_id), part_id=first.part_id, transform=from_matrix(m)
            )
            assembly.instances.append(made)
            new.append(made.id)
        validate_joints(Assembly.model_validate(assembly.model_dump()))
    ctx.emit("assembly.changed", ctx.project.load_assembly())
    return RepeatPartOut(instances=new)
