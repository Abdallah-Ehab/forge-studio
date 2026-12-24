"""Adding a gear that meshes with another one: its place, its teeth and its joints."""

from math import atan2, cos, pi, sin
from typing import Annotated

import numpy as np
from forge_core.errors import NotFound, ValidationFailed
from forge_core.schemas import Id, Joint, Model, Params, Part, PartInstance, Stage
from forge_core.store import ProjectStore
from forge_core.units import Length, Quantity, q
from forge_mechanical.assembly import validate_joints
from forge_mechanical.geometry import from_matrix, mm_vector, to_matrix
from forge_mechanical.library import generate
from forge_mechanical.stdlib import gear_centre_distance
from pydantic import Field

from forge_tools.mechanical import PartSource, build_part, free_id, given_mass
from forge_tools.registry import ToolContext, tool

_SAME = ("module", "width", "pressure_angle", "backlash")


class AddGearIn(Model):
    instance_id: Id = Field(description="A spur gear in the assembly, made with the generator spur_gear")
    teeth: Annotated[int, Field(ge=6, le=400)]
    direction: Quantity = Field(
        default_factory=lambda: q(0, "deg"),
        description="Where the new gear goes, seen along the axis: 0 is towards x, or towards y for a gear "
        "whose axis is x, and it goes on counterclockwise",
    )
    bore: Length | None = Field(default=None, description="Hole in the middle. Left out: as in the first one")


class AddGearOut(Model):
    instance_id: Id
    part_id: Id
    distance: Length = Field(description="Between the two axles")
    ratio: float = Field(
        description="Turns of the first gear for one of the new one, negative because it reverses"
    )
    joints: list[Id] = Field(description="All that are new: turning ones and the coupling")


def _gear_of(store: ProjectStore, part: Part) -> Part:
    """The gear itself, also when other shapes were joined to it or cut out of it."""
    while part.combined:
        part = store.load_part(part.combined.first)
    if part.generator != "spur_gear":
        raise ValidationFailed(f"{part.name} isn't a gear from the generator spur_gear")
    return part


def _number(part: Part, name: str) -> float:
    value = part.parameters[name]
    unit = "deg" if name == "pressure_angle" else "mm"
    return float(value.m_as(unit)) if isinstance(value, Quantity) else float(str(value))


def _towards(turned: np.ndarray, angle: float) -> np.ndarray:
    """The unit vector across the axis of a gear with this rotation."""
    axis = turned[:, 2]
    start = np.eye(3)[1] if abs(axis[0]) > 0.99 else np.eye(3)[0]
    start = start - axis * (start @ axis)
    start /= np.linalg.norm(start)
    return start * cos(angle) + np.cross(axis, start) * sin(angle)


def meshing_turn(teeth: int, new_teeth: int, contact: float) -> float:
    """How far the new gear is turned relative to the first (rad), so that a gap faces each tooth. `contact`
    is the direction to the new gear in the first one's own coordinates. Every gear has a tooth at its x."""
    ahead = contact * teeth / (2 * pi)  # in teeth, from a tooth of the first gear to the contact
    return contact + pi - (0.5 - ahead) * 2 * pi / new_teeth


@tool(
    name="assembly_add_gear",
    title="Add meshing gear",
    read_only=False,
    destructive=False,
    stage=Stage.MECH_DESIGN,
    long_running=True,
)
def assembly_add_gear(ctx: ToolContext, inp: AddGearIn) -> AddGearOut:
    """Make a spur gear that meshes with one in the assembly, and place it: at the right distance, with its
    teeth in the gaps, turning on the same carrier, and coupled with the right ratio. A gear without a joint
    gets one on the ground first. Repeat it with the new gear for a longer train. Changing the teeth of a gear
    afterwards doesn't move the others."""
    if not inp.direction.is_compatible("deg"):
        raise ValidationFailed("the direction needs a unit such as deg")
    store = ctx.project
    with store.lock("parts"):
        assembly = store.load_assembly()
        first = next((i for i in assembly.instances if i.id == inp.instance_id), None)
        if first is None:
            raise NotFound(f"no part {inp.instance_id!r} in the assembly")
        gear = _gear_of(store, store.load_part(first.part_id))
        joint = next((j for j in assembly.joints if j.child == first.id), None)
        pose = to_matrix(first.transform)
        axis = pose[:3, 2]
        if joint and joint.kind != "revolute":
            raise ValidationFailed(
                f"{gear.name} is held by {joint.id}, which doesn't turn; remove that first"
            )
        if joint:
            beside = np.cross(axis, np.array(joint.origin.m_as("mm")) - pose[:3, 3])
            if abs(np.array(joint.axis) @ axis) < 0.9999 or np.linalg.norm(beside) > 0.01:
                raise ValidationFailed(f"{gear.name} doesn't turn around its own middle, see {joint.id}")

        teeth, module = int(_number(gear, "teeth")), _number(gear, "module")
        distance = gear_centre_distance(module, teeth, inp.teeth)
        way = _towards(pose[:3, :3], inp.direction.m_as("rad"))
        local = pose[:3, :3].T @ way
        turn = meshing_turn(teeth, inp.teeth, atan2(local[1], local[0]))
        spin = np.eye(4)
        spin[:2, :2] = [[cos(turn), -sin(turn)], [sin(turn), cos(turn)]]
        placed = pose @ spin
        placed[:3, 3] = pose[:3, 3] + way * distance

        largest = module * inp.teeth - 4.5 * module  # as the generator has it
        bore = inp.bore.m_as("mm") if inp.bore else min(_number(gear, "bore"), max(0.0, round(largest, 1)))
        wanted = {n: gear.parameters[n] for n in _SAME} | {"teeth": inp.teeth, "bore": q(bore, "mm")}
        _, wanted = generate("spur_gear", wanted)  # with every parameter, and refused here if it can't be
        part = next(
            (
                p
                for p in store.list_parts()
                if _is_same(p, wanted, gear.material) and not given_mass(store, p)
            ),
            None,
        )
        if part is None:
            taken = {p.id for p in store.list_parts()}
            base = part_id = f"gear-{inp.teeth}"
            number = 1
            while part_id in taken:
                number += 1
                part_id = f"{base}-{number}"
            source = PartSource(generator="spur_gear", parameters=wanted, material=gear.material)
            part = build_part(ctx, part_id, f"Gear with {inp.teeth} teeth", source, None).part
            ctx.emit("cad.part_created", part)

        new_joints: list[Joint] = []
        with store.edit_assembly() as assembly:
            made = PartInstance(id=free_id(assembly, part.id), part_id=part.id, transform=from_matrix(placed))
            assembly.instances.append(made)
            used = {j.id for j in assembly.joints}

            def name(wanted_id: str) -> str:
                found, number = wanted_id, 1
                while found in used:
                    number += 1
                    found = f"{wanted_id}-{number}"
                used.add(found)
                return found

            along = [float(v) + 0.0 for v in (axis / np.linalg.norm(axis)).round(9)]
            if joint is None:
                at = mm_vector(pose[:3, 3].round(6))
                joint = Joint(
                    id=name(f"{first.id}-joint"), kind="revolute", child=first.id, origin=at, axis=along
                )
                new_joints.append(joint)
            # Around the same direction as the first joint, or the ratio would have the other sign.
            turning = Joint(id=name(f"{made.id}-joint"), kind="revolute", parent=joint.parent, child=made.id,
                            origin=mm_vector(placed[:3, 3].round(6)), axis=joint.axis)  # fmt: skip
            ratio = -inp.teeth / teeth
            mesh = Joint(id=name(f"{first.id}-{made.id}"), kind="gear", driver_joint_id=joint.id,
                         driven_joint_id=turning.id, ratio=ratio)  # fmt: skip
            new_joints += [turning, mesh]
            assembly.joints += new_joints
            validate_joints(type(assembly).model_validate(assembly.model_dump()))
    ctx.emit("assembly.changed", store.load_assembly())
    return AddGearOut(
        instance_id=made.id, part_id=part.id, distance=q(distance, "mm"), ratio=ratio,
        joints=[j.id for j in new_joints],
    )  # fmt: skip


def _is_same(part: Part, parameters: Params, material: str | None) -> bool:
    plain = not (part.holes or part.hollow or part.mirrored or part.edges or part.snaps or part.component_id)
    same = part.generator == "spur_gear" and part.material == material and plain
    return same and all(_equal(part.parameters.get(n), v) for n, v in parameters.items())


def _equal(a: object, b: object) -> bool:
    if isinstance(a, Quantity) and isinstance(b, Quantity):
        return a.is_compatible(b.unit) and abs(a.m_as(b.unit) - b.value) < 1e-9
    return a == b
