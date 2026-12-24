"""Making one part out of two that are in the assembly, and taking them apart again.

The new part remembers what it's made of, and is made again when one of these changes.
"""

from collections.abc import Callable
from typing import Annotated

import numpy as np
from build123d.topology import Shape
from forge_core.errors import Conflict, NotFound, ValidationFailed
from forge_core.schemas import (
    Assembly,
    Combined,
    CombineWay,
    Id,
    Joint,
    Model,
    Part,
    PartInstance,
    Stage,
    Transform,
)
from forge_core.store import ProjectStore
from forge_core.units import Length, q
from forge_mechanical.enclosure import BASE, LID
from forge_mechanical.geometry import from_matrix, to_matrix
from forge_mechanical.stdlib import GENERATORS
from pydantic import Field

from forge_tools.cases import load_contents
from forge_tools.fastenings import load_fastenings
from forge_tools.mechanical import (
    PartOut,
    PartSource,
    build_part,
    build_shape,
    combined_shape,
    finished,
    followers,
    free_id,
    part_shape,
    rebuild,
    shape_checks,
    source_of,
)
from forge_tools.registry import ToolContext, tool

_ENDING = {"join": "joined", "cut": "cut", "overlap": "overlap"}


class CombineIn(Model):
    first: Id = Field(
        description="Instance in the assembly. The new part gets its place, joints and material"
    )
    second: Id = Field(description="Instance that is added to it or cut out of it, where it is now")
    way: CombineWay = Field(
        description="join: both as one part. cut: the first without the second. overlap: only what both share"
    )
    keep: bool = Field(
        default=False,
        description="Only for cut: the second stays in the assembly, for example a motor that gets a pocket",
    )
    gap: Length = Field(
        default_factory=lambda: q(0, "mm"),
        description="Only for cut: this much room on every side of the second. About 0.2 mm lets a printed "
        "part slide in",
    )
    copies: bool | list[Id] = Field(
        default=False,
        description="Not for overlap: also with every other instance of the same part as the second, such as "
        "all pins of a ring made with assembly_repeat_part. Or only with these instances",
    )
    written: bool = Field(
        default=False,
        description="The second is letters on a face of the first, as cad_write_on_part places them. They "
        "stay on that face when a size changes",
    )
    name: Annotated[str, Field(min_length=1, max_length=80)] | None = None


class CombineOut(PartOut):
    instance_id: Id


def _bought(part: Part) -> bool:
    generator = GENERATORS.get(part.generator or "")
    return bool(part.component_id or (generator and generator.category in ("fastener", "motor")))


def _find(assembly: Assembly, instance_id: Id) -> PartInstance:
    for i in assembly.instances:
        if i.id == instance_id:
            return i
    raise NotFound(f"no part {instance_id!r} in the assembly")


def _held_by(assembly: Assembly, gone: PartInstance, other: Id) -> list[str]:
    """What would hang in the air without this instance. A fixed joint between the two goes with it."""
    joints = [j for j in assembly.joints if gone.id in (j.parent, j.child)]
    joints = [j for j in joints if not _between(j, gone.id, other)]
    return [j.id for j in joints] + [x.id for x in assembly.loads if x.instance_id == gone.id]


def _between(j: Joint, a: Id, b: Id) -> bool:
    return j.kind == "fixed" and {j.parent, j.child} == {a, b}


def _join_again(assembly: Assembly, made: Combined, first: Id, back_as: dict[Id, Id]) -> None:
    """The fixed joints between the parts, which went away when they became one."""
    if made.first_instance != first:
        return  # a copy of the combined part, which never had them
    names = {**back_as, first: first}
    for j in made.held:
        new = j.model_copy(update={"parent": names[j.parent or first], "child": names[j.child or first]})
        if not any(x.id == j.id or x.child == new.child for x in assembly.joints):
            assembly.joints.append(new)


def _refuse_joined(store: ProjectStore, instances: list[PartInstance], parts: dict[Id, Part]) -> None:
    for i in instances:
        if joints := [f.id for f in load_fastenings(store) if i.id in f.instances]:
            raise ValidationFailed(
                f"{parts[i.part_id].name} is held by {', '.join(joints)}; undo that first (fasten_remove)"
            )


def _uses(part: Part) -> set[Id]:
    return {part.combined.first, part.combined.second} if part.combined else set()


def live_parts(store: ProjectStore) -> set[Id]:
    """Every part in the assembly, and those that these are made of."""
    parts = {p.id: p for p in store.list_parts()}
    found: set[Id] = set()
    todo = [i.part_id for i in store.load_assembly().instances]
    while todo:
        part = parts.get(todo.pop())
        if part and part.id not in found:
            found.add(part.id)
            todo += [*_uses(part), *([part.piece.of] if part.piece else [])]
    return found


@tool(
    name="cad_combine_parts",
    title="Combine two parts",
    read_only=False,
    destructive=True,
    stage=Stage.MECH_DESIGN,
    long_running=True,
)
def cad_combine_parts(ctx: ToolContext, inp: CombineIn) -> CombineOut:
    """Make one part out of two in the assembly, as they lie there: join them, cut the second out of the
    first, or keep only what they share. Its two shapes stay in the project, and when their dimensions change,
    the combined part follows. Undo it with cad_take_apart. Good for shapes that no generator makes, and for a
    pocket that fits another part (cut with keep)."""
    store = ctx.project
    if inp.first == inp.second:
        raise ValidationFailed("choose two different parts")
    if inp.way != "cut" and (inp.keep or inp.gap.m_as("mm")):
        raise ValidationFailed("keep and gap are only for cutting")
    if inp.written and (inp.way == "overlap" or inp.keep or inp.copies or inp.gap.m_as("mm")):
        raise ValidationFailed("letters can only be cut out or joined, without a gap or copies")
    if inp.copies and inp.way == "overlap":
        raise ValidationFailed("an overlap is between two parts only")
    if not 0 <= inp.gap.m_as("mm") <= 20:
        raise ValidationFailed("the gap goes from 0 to 20 mm")
    with store.lock("parts"):
        parts = {p.id: p for p in store.list_parts()}
        assembly = store.load_assembly()
        first, second = _find(assembly, inp.first), _find(assembly, inp.second)
        a, b = parts[first.part_id], parts[second.part_id]
        if _bought(a) or (inp.way != "cut" and _bought(b)):
            name = a.name if _bought(a) else b.name
            raise ValidationFailed(f"{name} is a bought part, so it can't become part of another one")
        for part in (a, b):
            if part.piece:
                raise ValidationFailed(f"{part.name} is a piece of a split part; put that together first")
        if (a.id in (BASE, LID) or (b.id in (BASE, LID) and not inp.keep)) and load_contents(store):
            raise ValidationFailed("the case is made and checked from its own sizes, so it can't be combined")
        copies = [i for i in assembly.instances if i.part_id == b.id and i.id not in (first.id, second.id)]
        if isinstance(inp.copies, list):
            if unknown := set(inp.copies) - {i.id for i in copies}:
                raise ValidationFailed(f"{', '.join(sorted(unknown))}: no other instance of {b.name}")
            copies = [i for i in copies if i.id in inp.copies]
        copies = copies if inp.copies else []
        _refuse_joined(store, [first] if inp.keep else [first, second, *copies], parts)
        if not inp.keep:
            for i in (second, *copies):
                if held := _held_by(assembly, i, first.id):
                    raise ValidationFailed(
                        f"{', '.join(held)} hold on to {b.name}; move them to {a.name} first"
                    )

        between = [second.id, *(i.id for i in copies)]
        held_joints = [j for j in assembly.joints if any(_between(j, first.id, x) for x in between)]
        held_joints = [] if inp.keep else held_joints

        def seen_from_first(i: PartInstance) -> Transform:
            return from_matrix(np.linalg.inv(to_matrix(first.transform)) @ to_matrix(i.transform))

        combined = Combined(
            way=inp.way, first=a.id, second=b.id, place=seen_from_first(second), gap=inp.gap, kept=inp.keep,
            held=held_joints, written=inp.written,
            first_instance=first.id, second_instance=second.id,
            also=[PartInstance(id=i.id, part_id=b.id, transform=seen_from_first(i)) for i in copies],
        )  # fmt: skip
        live, base, number = live_parts(store), f"{a.id}-{_ENDING[inp.way]}", 1
        part_id = base
        while (old := parts.get(part_id)) and not (old.combined and part_id not in live):
            number += 1
            part_id = f"{base}-{number}"
        source = PartSource(combined=combined, material=a.material)
        out = build_part(ctx, part_id, inp.name or a.name, source, None)
        ctx.emit("cad.part_updated" if old else "cad.part_created", out.part)
        with store.edit_assembly() as assembly:
            _find(assembly, first.id).part_id = part_id
            if not inp.keep:
                gone = {second.id, *(i.id for i in copies)}
                assembly.joints = [
                    j for j in assembly.joints if not any(_between(j, first.id, g) for g in gone)
                ]
                assembly.instances = [i for i in assembly.instances if i.id not in gone]
    ctx.emit("assembly.changed", store.load_assembly())
    return CombineOut(**dict(out), instance_id=first.id)


class ApartIn(Model):
    instance_id: Id = Field(description="Where the combined part is in the assembly")
    second: Id | None = Field(default=None, description="Id for the second part, which comes back")


class ApartOut(Model):
    first: Id = Field(description="Instance that is the first part again")
    second: Id | None = Field(description="Instance that is back, unless it had stayed in the assembly")
    also: list[Id] = Field(description="The other copies of the second part that are back")


@tool(
    name="cad_take_apart",
    title="Take a combined part apart",
    read_only=False,
    destructive=True,
    stage=Stage.MECH_DESIGN,
)
def cad_take_apart(ctx: ToolContext, inp: ApartIn) -> ApartOut:
    """Undo cad_combine_parts at one place in the assembly: both parts are there again. Holes that were
    drilled into the combined part are lost."""
    store = ctx.project
    with store.lock("parts"):
        parts = {p.id: p for p in store.list_parts()}
        with store.edit_assembly() as assembly:
            instance = _find(assembly, inp.instance_id)
            part = parts[instance.part_id]
            if part.combined is None:
                raise ValidationFailed(f"{part.name} isn't made of two parts")
            _refuse_joined(store, [instance], parts)
            made = part.combined
            instance.part_id = made.first
            back = None
            also: list[Id] = [i.id for i in made.also] if made.kept else []
            if not made.kept:
                here = to_matrix(instance.transform)
                back_as: dict[Id, Id] = {}
                once = [PartInstance(id=inp.second or made.second, part_id=made.second, transform=made.place)]
                for i in once + made.also:
                    at = from_matrix(here @ to_matrix(i.transform))
                    new = PartInstance(id=free_id(assembly, i.id), part_id=made.second, transform=at)
                    assembly.instances.append(new)
                    also += [new.id] if back else []
                    back = back or new.id
                    back_as[made.second_instance or i.id if i is once[0] else i.id] = new.id
                _join_again(assembly, made, instance.id, back_as)
    ctx.emit("assembly.changed", store.load_assembly())
    return ApartOut(first=instance.id, second=back, also=also)


def _follow_parts(ctx: ToolContext, old: Part, source: PartSource) -> Callable[[], None] | None:
    """When a shape changes that others are made of, they are made again. If one of them can't be, nothing
    changes."""
    store = ctx.project
    live = live_parts(store)
    users = [p for p in store.list_parts() if p.id in live and old.id in _uses(p)]
    if not users:
        return None
    new = {old.id: build_shape(ctx, source).shape}

    def shape_of(part_id: Id) -> Shape:
        return new.get(part_id) or part_shape(store, part_id)

    todo = list(users)
    while todo:
        part = todo.pop(0)
        made = part.combined
        assert made is not None
        try:
            first, second = shape_of(made.first), shape_of(made.second)
            shape, _ = combined_shape(first, second, made)
        except ValidationFailed as exc:
            raise Conflict(f"{part.name} is made of it, and then {exc.message}") from exc
        new[part.id] = finished(shape, source_of(store, part))
        for check in shape_checks:
            check(ctx, part, new[part.id])
        todo += [p for p in store.list_parts() if p.id in live and part.id in _uses(p)]

    def make_again() -> None:
        for part in users:
            rebuild(ctx, part, source_of(store, part))

    return make_again


followers.append(_follow_parts)
