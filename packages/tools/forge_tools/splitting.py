"""Splitting a part that is too large for the printer into pieces, and putting it back together.

A piece is a part of its own, cut from the whole. The first piece takes the whole's place in the assembly,
so joints, motors and loads stay where they are. The others are fixed to it.
"""

from collections.abc import Callable
from typing import Annotated, Literal

import numpy as np
from build123d.topology import Shape
from forge_core.errors import Conflict, NotFound, ValidationFailed
from forge_core.schemas import (
    Id,
    Joint,
    MaterialProfile,
    Model,
    Params,
    Part,
    PartHole,
    PartInstance,
    PartPrinting,
    Piece,
    PrinterProfile,
    Stage,
    Transform,
)
from forge_core.store import ProjectStore
from forge_core.units import Length, Quantity, q
from forge_mechanical.edges import work_edges
from forge_mechanical.enclosure import BASE, LID
from forge_mechanical.fastening import Fastening, turn_to
from forge_mechanical.geometry import mm_vector, to_matrix
from forge_mechanical.printability import print_mesh, resting_positions
from forge_mechanical.splitting import AXES, ROOM_LEFT, SplitPlan, choose_cuts, extent, plan_split, slab
from forge_mechanical.stdlib import GENERATORS
from pydantic import Field

from forge_tools.cases import load_contents
from forge_tools.dimensions import Lock, parts_lock
from forge_tools.fastenings import SPLIT_ENDING, load_fastenings, save_fastenings
from forge_tools.mechanical import (
    PartSource,
    build_part,
    build_shape,
    followers,
    given_mass,
    part_shape,
    rebuild,
    shape_checks,
)
from forge_tools.registry import ToolContext, tool

NOTES = [
    "Print the pieces, put the pins in with glue, then glue the pieces together.",
    "Try the pin in a small test piece first: printed holes often come out smaller.",
    "Forge doesn't check how strong the glued place is. Don't cut where the part carries its main load.",
]

GIVEN_MASS = "The weight that was given for this part is replaced by an estimate from the material."


class SplitIn(Model):
    part_id: Id
    axis: Literal["x", "y", "z"] | None = Field(
        default=None, description="Direction along which the pieces lie, in the part's coordinates"
    )
    cuts: Annotated[list[Length], Field(min_length=1, max_length=5)] | None = Field(
        default=None, description="Where to cut along that axis, going up. Left out: Forge chooses"
    )
    pin_diameter: Length | None = Field(
        default=None,
        description="Of the pins between the pieces; 0 mm for only glue. Left out: Forge chooses",
    )


class PieceOut(Model):
    size: list[float] = Field(description="Along x, y and z, in mm")
    fits: bool


class CutOut(Model):
    at: Length
    glued_area: Quantity
    pins: int


class SplitPlanOut(Model):
    part_id: Id
    text: str = Field(description="The plan in words")
    axis: Literal["x", "y", "z"]
    cuts: list[CutOut]
    pin_diameter: Length | None
    pieces: list[PieceOut]
    locked: Lock | None = Field(description="Why the part can't be split right now, if so")
    notes: list[str]


# --- What belongs together ------------------------------------------------------------------------


def _pieces(store: ProjectStore, whole_id: str) -> list[Part]:
    """The pieces of a part that is split now, in order."""
    found = [p for p in store.list_parts() if p.piece and p.piece.of == whole_id]
    found.sort(key=lambda p: p.piece.number if p.piece else 0)
    if not found:
        return []
    count = found[0].piece.count if found[0].piece else 0  # after a split into fewer, old ones are left
    found = found[:count]
    used = {i.part_id for i in store.load_assembly().instances}
    return found if any(p.id in used or _pieces(store, p.id) for p in found) else []


def _joint_id(whole_id: str) -> str:
    return f"{whole_id}{SPLIT_ENDING}"


def _places(store: ProjectStore, part_id: str) -> list[str]:
    return [i.id for i in store.load_assembly().instances if i.part_id == part_id]


def _base(store: ProjectStore, whole: Part, instance: str) -> str:
    """What the names of its pieces begin with. A first piece has the instance id of its whole, so the
    numbers of the pieces keep the names apart when it's split again."""
    numbers: list[str] = []
    while whole.piece:
        numbers.insert(0, str(whole.piece.number))
        whole = store.load_part(whole.piece.of)
    return "-".join([instance, *numbers])


def _in_joints(store: ProjectStore, instances: set[str]) -> list[str]:
    """The joints that somebody made with fasten_parts there."""
    found = [f for f in load_fastenings(store) if set(f.instances) & instances]
    return [f.id for f in found if not f.id.endswith(SPLIT_ENDING)]


def _refuse(store: ProjectStore, part: Part) -> None:
    generator = GENERATORS.get(part.generator or "")
    if part.component_id or (generator and generator.category in ("fastener", "motor")):
        raise ValidationFailed(f"{part.name} is a bought part, so it can't be split")
    if _pieces(store, part.id):
        raise Conflict(f"{part.name} is split already; put it back together first")
    places = _places(store, part.id)
    if not places:
        raise ValidationFailed(f"{part.name} isn't in the assembly; add it first")
    if part.id in (BASE, LID) and load_contents(store):
        raise ValidationFailed("the case is checked as one piece, so it can't be split; make it smaller")
    if joints := _in_joints(store, set(places)):
        raise ValidationFailed(
            f"{part.name} is joined by {', '.join(joints)}. Undo that joint first (fasten_remove), split the "
            "part, and join the pieces again"
        )


# --- Planning -------------------------------------------------------------------------------------


def _profiles(store: ProjectStore, part: Part) -> tuple[PrinterProfile, MaterialProfile]:
    plan = store.load_print_plan()
    choice = plan.parts.get(part.id) or PartPrinting()
    material = choice.material or plan.material
    if plan.printer is None or material is None:
        raise ValidationFailed("choose a printer and a material first, so that Forge knows what fits")
    return plan.printer, material


def _bed(printer: PrinterProfile) -> tuple[float, float, float]:
    return printer.bed_x.m_as("mm"), printer.bed_y.m_as("mm"), printer.height.m_as("mm")


def _plan(store: ProjectStore, part: Part, shape: Shape, inp: SplitIn) -> SplitPlan:
    printer, material = _profiles(store, part)
    x, y, z = _bed(printer)
    axis = inp.axis
    if inp.cuts is None:
        axis, cuts = choose_cuts(shape, (x - ROOM_LEFT, y - ROOM_LEFT, z), axis)
    elif axis is None:
        raise ValidationFailed("give the axis for these cuts")
    else:
        cuts = [c.m_as("mm") for c in inp.cuts]
    pin = inp.pin_diameter.m_as("mm") if inp.pin_diameter else None
    return plan_split(shape, axis, cuts, material.clearance.m_as("mm"), material.min_wall.m_as("mm"), pin)


def _words(plan: SplitPlan, pieces: list[PieceOut]) -> str:
    where = " and ".join(f"{c.at:.4g} mm" for c in plan.cuts)
    text = f"{len(pieces)} pieces along {plan.axis.upper()}, cut at {where}. They are glued"
    if plan.pins:
        count = sum(len(c.pins) for c in plan.cuts)
        text += f", and {count} pin{'s' * (count > 1)} of {plan.pins.diameter:g} x {plan.pins.length:g} mm "
        text += f"line{'s' * (count == 1)} them up."
    else:
        text += ". There is no room for pins, so hold them in line while the glue sets."
    if not all(p.fits for p in pieces):
        text += " Some pieces are still too large for the printer: split those once more."
    return text


class PartIn(Model):
    part_id: Id


@tool(
    name="print_plan_split",
    title="Plan a split",
    read_only=True,
    destructive=False,
    recorded=False,
)
def print_plan_split(ctx: ToolContext, inp: SplitIn) -> SplitPlanOut:
    """Show how a part that is too large for the project's printer would be split, without changing it: the
    cuts, the size of the pieces and whether each fits, the area to glue, and the pins that line them up.
    Forge looks for the fewest pieces, cuts around round holes, and only puts pins where the material is
    thick enough. Then ask the user, and use print_split_part with the same input."""
    store = ctx.project
    part = store.load_part(inp.part_id)
    _refuse(store, part)
    shape = part_shape(store, part.id)
    plan = _plan(store, part, shape, inp)
    pieces = []
    bed = _bed(_profiles(store, part)[0])
    for low, high in plan.bounds:
        ctx.check_cancelled()
        mesh = print_mesh(slab(shape, plan.axis, low, high))
        fits = any(p.fits for p in resting_positions(mesh, 90, bed))
        pieces.append(PieceOut(size=[round(float(v), 2) for v in mesh.size], fits=fits))
    return SplitPlanOut(
        part_id=part.id,
        text=_words(plan, pieces),
        axis=plan.axis,  # pyright: ignore[reportArgumentType]
        cuts=[
            CutOut(at=q(c.at, "mm"), glued_area=q(round(c.area, 1), "mm^2"), pins=len(c.pins))
            for c in plan.cuts
        ],
        pin_diameter=q(plan.pins.diameter, "mm") if plan.pins else None,
        pieces=pieces,
        locked=parts_lock(store),
        notes=[*NOTES, *([GIVEN_MASS] if given_mass(store, part) else [])],
    )


# --- Doing it -------------------------------------------------------------------------------------


class SplitOut(Model):
    pieces: list[Id] = Field(description="Ids of the parts")
    pin: Id | None
    notes: list[str]


def _pin_holes(whole_id: str, plan: SplitPlan, number: int) -> list[PartHole]:
    """The holes in one piece: at its lower cut they go up, and at its upper cut down."""
    if plan.pins is None:
        return []
    along = np.eye(3)[AXES.index(plan.axis)]
    out = []
    for cut, way in ((number - 2, 1), (number - 1, -1)):
        if 0 <= cut < len(plan.cuts):
            out += [
                PartHole(
                    fastening=_joint_id(whole_id),
                    diameter=q(plan.pins.hole, "mm"),
                    start=mm_vector(np.round(p - way * 0.01 * along, 4)),
                    end=mm_vector(np.round(p + way * plan.pins.depth * along, 4)),
                )
                for p in plan.cuts[cut].pins
            ]
    return out


def _make(ctx: ToolContext, whole: Part, plan: SplitPlan) -> list[str]:
    """Build or rebuild the pieces and the pin. Other joints of a piece keep their holes."""
    store = ctx.project
    ids = [f"{whole.id}-piece-{n}" for n in range(1, len(plan.bounds) + 1)]
    known = {p.id: p for p in store.list_parts()}
    for number, (part_id, (low, high)) in enumerate(zip(ids, plan.bounds, strict=True), 1):
        ctx.check_cancelled()
        ctx.progress((number - 1) / len(ids), f"making piece {number} of {len(ids)}")
        old = known.get(part_id)
        kept = [h for h in old.holes if h.fastening != _joint_id(whole.id)] if old else []
        source = PartSource(
            material=whole.material,
            holes=[*_pin_holes(whole.id, plan, number), *kept],
            snaps=old.snaps if old else [],
            edges=old.edges if old else [],
            piece=Piece(
                of=whole.id,
                number=number,
                count=len(ids),
                axis=plan.axis,  # pyright: ignore[reportArgumentType]
                low=q(low, "mm") if low is not None else None,
                high=q(high, "mm") if high is not None else None,
                pin_diameter=q(plan.pins.diameter, "mm") if plan.pins else None,
            ),
        )
        name = f"{whole.name}, piece {number} of {len(ids)}"
        if old:
            rebuild(ctx, old, source, name)
        else:
            ctx.emit("cad.part_created", build_part(ctx, part_id, name, source, None).part)
    if plan.pins:
        size: Params = {"diameter": q(plan.pins.diameter, "mm"), "length": q(plan.pins.length, "mm")}
        name = f"Pin {plan.pins.diameter:g} x {plan.pins.length:g} mm"
        made = build_part(
            ctx, f"{whole.id}-pin", name, PartSource(generator="straight_pin", parameters=size), None
        )
        event = "cad.part_updated" if f"{whole.id}-pin" in known else "cad.part_created"
        ctx.emit(event, made.part)
    return ids


def _pin_instances(whole_id: str, plan: SplitPlan, holder: PartInstance, base: str) -> list[PartInstance]:
    points = [p for c in plan.cuts for p in c.pins]
    at = to_matrix(holder.transform)
    along = at[:3, :3] @ np.eye(3)[AXES.index(plan.axis)]
    return [
        PartInstance(
            id=f"{base}-pin-{n}",
            part_id=f"{whole_id}-pin",
            transform=Transform(
                translation=mm_vector((at @ [*p, 1])[:3].round(5)), rotation=turn_to(along.tolist())
            ),
        )
        for n, p in enumerate(points, 1)
    ]


def _fixed(parent: str, child: str) -> Joint:
    return Joint(id=f"{child}-fixed", kind="fixed", parent=parent, child=child)


def _drop(items: list[Joint], gone: set[str]) -> list[Joint]:
    return [j for j in items if not (j.child in gone and j.kind == "fixed" and j.id == f"{j.child}-fixed")]


@tool(
    name="print_split_part",
    title="Split a part",
    read_only=False,
    destructive=False,
    stage=Stage.MECH_DESIGN,
    long_running=True,
)
def print_split_part(ctx: ToolContext, inp: SplitIn) -> SplitOut:
    """Split a part into glued pieces that fit the printer, wherever it's used. Look at print_plan_split
    first, and let the user choose. The first piece takes the part's place in the assembly, with its joints,
    motor and loads; the others and the pins are fixed to it. The whole part stays in the project: change its
    dimensions and the pieces follow. Earlier checks no longer count, so repeat them, and fasten_check too."""
    store = ctx.project
    with store.lock("parts"):
        whole = store.load_part(inp.part_id)
        _refuse(store, whole)
        plan = _plan(store, whole, part_shape(store, whole.id), inp)
        count = len(plan.bounds)
        known = {p.id: p for p in store.list_parts()}
        for number in range(1, count + 1):
            other = known.get(f"{whole.id}-piece-{number}")
            if other and not (other.piece and other.piece.of == whole.id):
                raise Conflict(f"another part is called {other.id!r}")
        if (pin := known.get(f"{whole.id}-pin")) and pin.generator != "straight_pin":
            raise Conflict(f"another part is called {pin.id!r}")
        places = _places(store, whole.id)
        taken = {i.id for i in store.load_assembly().instances}
        pins = sum(len(c.pins) for c in plan.cuts)
        bases = {i: _base(store, whole, i) for i in places}
        names = {f"{b}-piece-{n}" for b in bases.values() for n in range(2, count + 1)}
        names |= {f"{b}-pin-{n}" for b in bases.values() for n in range(1, pins + 1)}
        if clash := sorted(names & taken):
            raise Conflict(f"another part of the assembly is called {clash[0]!r}")
        ids = _make(ctx, whole, plan)
        with store.edit_print_plan() as printing:
            if whole.id in printing.parts:
                printing.parts |= dict.fromkeys(ids, printing.parts[whole.id])
        with store.edit_assembly() as assembly:
            for first in [i for i in assembly.instances if i.part_id == whole.id]:
                first.part_id = ids[0]
                added = [
                    PartInstance(
                        id=f"{bases[first.id]}-piece-{n}", part_id=part_id, transform=first.transform
                    )
                    for n, part_id in enumerate(ids[1:], 2)
                ]
                added += _pin_instances(whole.id, plan, first, bases[first.id])
                assembly.instances += added
                assembly.joints += [_fixed(first.id, i.id) for i in added]
        joints = [
            Fastening(
                id=_joint_id(b),
                method="glue",
                instances=[i, *(f"{b}-piece-{n}" for n in range(2, count + 1))],
            )
            for i, b in bases.items()
        ]
        save_fastenings(store, [*load_fastenings(store), *joints])
    ctx.emit("assembly.changed", store.load_assembly())
    return SplitOut(pieces=ids, pin=f"{whole.id}-pin" if plan.pins else None, notes=NOTES)


@tool(
    name="print_join_part",
    title="Put a part back together",
    read_only=False,
    destructive=True,
    stage=Stage.MECH_DESIGN,
    long_running=True,
)
def print_join_part(ctx: ToolContext, inp: PartIn) -> SplitOut:
    """Undo print_split_part: the whole part takes the place of its pieces again. Give the id of the whole, or
    of any piece."""
    store = ctx.project
    with store.lock("parts"):
        part = store.load_part(inp.part_id)
        if part.piece and not _pieces(store, part.id):
            part = store.load_part(part.piece.of)
        pieces = _pieces(store, part.id)
        if not pieces:
            raise NotFound(f"{part.name} isn't split")
        if again := [p.name for p in pieces if _pieces(store, p.id)]:
            raise Conflict(f"{', '.join(again)} is split again; put that back together first")
        firsts = _places(store, pieces[0].id)
        ours = {p.id for p in pieces} | {f"{part.id}-pin"}
        every = {i.id for i in store.load_assembly().instances if i.part_id in ours}
        own = {_joint_id(_base(store, part, i)) for i in firsts}
        if joints := _in_joints(store, every):
            raise ValidationFailed(
                f"the pieces are joined by {', '.join(joints)}; undo that joint first (fasten_remove)"
            )
        gone = every - set(firsts)
        with store.edit_assembly() as assembly:
            left = _drop(assembly.joints, gone)
            held = [j.id for j in left if gone & {j.parent, j.child}]
            held += [x.id for x in assembly.loads if x.instance_id in gone]
            if held:
                raise ValidationFailed(
                    f"{', '.join(held)} hold on to a piece; move them to {firsts[0]!r} first"
                )
            assembly.joints = left
            assembly.instances = [i for i in assembly.instances if i.id not in gone]
            for i in assembly.instances:
                if i.part_id == pieces[0].id:
                    i.part_id = part.id
        save_fastenings(store, [f for f in load_fastenings(store) if f.id not in own])
        for piece in pieces:  # holes of joints that are undone must not come back with the next split
            piece.holes, piece.snaps, piece.edges = [], [], []
            store.save_part(piece)
    ctx.emit("assembly.changed", store.load_assembly())
    return SplitOut(pieces=[], pin=None, notes=[])


def _cut_again(ctx: ToolContext, old: Part, shape: Shape) -> SplitPlan | None:
    """How the pieces of this part are cut when it gets a new shape: at the same share of its length."""
    store = ctx.project
    pieces = _pieces(store, old.id)
    if not pieces or pieces[0].piece is None:
        return None
    first = pieces[0].piece
    was, now = extent(part_shape(store, old.id), first.axis), extent(shape, first.axis)
    scale = (now[1] - now[0]) / (was[1] - was[0])
    cuts = [
        round(now[0] + (p.piece.high.m_as("mm") - was[0]) * scale, 2)
        for p in pieces
        if p.piece and p.piece.high
    ]
    _, material = _profiles(store, old)
    pin = first.pin_diameter.m_as("mm") if first.pin_diameter else 0.0
    plan = plan_split(
        shape, first.axis, cuts, material.clearance.m_as("mm"), material.min_wall.m_as("mm"), pin
    )
    for piece, (low, high) in zip(pieces, plan.bounds, strict=True):
        if piece.edges:
            try:
                work_edges(slab(shape, first.axis, low, high), piece.edges)
            except ValidationFailed as exc:
                raise Conflict(f"the edges of {piece.name} can't be made again: {exc.message}") from exc
    return plan


def _follow_whole(ctx: ToolContext, old: Part, source: PartSource) -> Callable[[], None] | None:
    """When a split part changes, its pieces are cut again."""
    store = ctx.project
    if not _pieces(store, old.id):
        return None
    plan = _cut_again(ctx, old, build_shape(ctx, source).shape)
    if plan is None:
        return None

    def cut_again() -> None:
        whole = store.load_part(old.id)
        _make(ctx, whole, plan)
        with store.edit_assembly() as assembly:
            pins = {i.id for i in assembly.instances if i.part_id == f"{whole.id}-pin"}
            holders = {j.parent for j in assembly.joints if j.child in pins}
            assembly.joints = _drop(assembly.joints, pins)
            assembly.instances = [i for i in assembly.instances if i.id not in pins]
            for holder in [i for i in assembly.instances if i.id in holders]:
                added = _pin_instances(whole.id, plan, holder, _base(store, whole, holder.id))
                assembly.instances += added
                assembly.joints += [_fixed(holder.id, i.id) for i in added]
        ctx.emit("assembly.changed", store.load_assembly())

    return cut_again


def _check_whole(ctx: ToolContext, part: Part, shape: Shape) -> None:
    _cut_again(ctx, part, shape)


followers.append(_follow_whole)
shape_checks.append(_check_whole)
