"""Changing the shape of a part with the mouse: holes, edges, hollowing it out, and its mirror image.
Agents write scripts, but they can use these tools too."""

import uuid
from typing import Annotated, Any, Literal

import numpy as np
from build123d import Plane, Vector, mirror
from build123d.topology import Shape
from forge_core.errors import NotFound, ValidationFailed
from forge_core.schemas import EdgeWork, Hollow, Id, Model, Part, PartHole, PartInstance, Side, Stage
from forge_core.units import Length, LengthVec3, Mass, q
from forge_mechanical.assembly import pose
from forge_mechanical.fastening import Fastening, Size
from forge_mechanical.geometry import from_matrix, mm_vector, placed, to_matrix
from forge_mechanical.report import geometry_report
from forge_mechanical.spot import surface_spot
from forge_mechanical.stdlib import GENERATORS
from pydantic import Field

from forge_tools.combining import live_parts
from forge_tools.fastenings import BY_HAND, fasten_parts, load_fastenings, set_cuts
from forge_tools.mechanical import PartSource, build_part, free_id, part_shape, rebuild, source_of
from forge_tools.registry import ToolContext, tool

_BESIDE_MM = 5.0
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


# --- Edges ---------------------------------------------------------------------------------------


def _not_bought(part: Part, so: str) -> None:
    generator = GENERATORS.get(part.generator or "")
    if part.component_id or (generator and generator.category in ("fastener", "motor")):
        raise ValidationFailed(f"{part.name} is a bought part, so {so}")


class EdgesIn(Model):
    part_id: Id
    edges: Annotated[list[EdgeWork], Field(max_length=4)] = Field(
        description="All that should be done, in this order. It replaces what was there; empty: sharp again"
    )


class EdgesOut(Model):
    part_id: Id
    edges: list[EdgeWork]


@tool(
    name="cad_work_edges",
    title="Round or bevel edges",
    read_only=False,
    destructive=True,
    stage=Stage.MECH_DESIGN,
    long_running=True,
)
def cad_work_edges(ctx: ToolContext, inp: EdgesIn) -> EdgesOut:
    """Round or bevel all edges of a part, or only those at its top, at its bottom or standing upright. It's
    done again whenever the part gets other dimensions. Holes that are drilled later keep sharp edges.
    Rounded edges at the bottom print badly, and a bevel there prints well."""
    store = ctx.project
    if len({e.which for e in inp.edges}) != len(inp.edges):
        raise ValidationFailed("name each group of edges only once")
    if not all(0.1 <= e.size.m_as("mm") <= 200 for e in inp.edges):
        raise ValidationFailed("the size goes from 0.1 to 200 mm")
    with store.lock("parts"):
        part = store.load_part(inp.part_id)
        _not_bought(part, "its edges stay as they are")
        rebuild(ctx, part, source_of(store, part).model_copy(update={"edges": inp.edges}))
    return EdgesOut(part_id=part.id, edges=inp.edges)


# --- Screws ---------------------------------------------------------------------------------------

_LENGTHS = (5, 6, 8, 10, 12, 16, 20, 25, 30, 35, 40, 45, 50, 60, 70, 80)  # mm, as shops sell them


class ScrewHereIn(Model):
    instance_id: Id = Field(description="The part under the head, as it lies in the assembly")
    point: LengthVec3 = Field(description="Where the head goes, on a flat face, in that part's coordinates")
    size: Size = "M3"
    nut: bool = Field(default=False, description="With a nut on the other side")


class ScrewHereOut(Model):
    fastening: Fastening
    into: Id = Field(description="The part that was found underneath")
    not_checked: list[str]


def _underneath(ctx: ToolContext, top: Id, inside: np.ndarray, way: np.ndarray, deep: float) -> Id:
    """The part that begins where `top` ends, seen along the screw."""
    assembly = ctx.project.load_assembly()
    poses = pose(assembly)
    below = Vector(*(float(v) for v in inside + way * (deep + 0.4)))
    for instance in assembly.instances:
        if instance.id == top:
            continue
        shape = placed(part_shape(ctx.project, instance.part_id), poses[instance.id])
        if any(solid.is_inside(below) for solid in shape.solids()):
            return instance.id
    raise ValidationFailed("there is no other part right underneath, so there is nothing to screw into")


@tool(
    name="fasten_screw_here",
    title="Put a screw here",
    read_only=False,
    destructive=False,
    stage=Stage.MECH_DESIGN,
    long_running=True,
)
def fasten_screw_here(ctx: ToolContext, inp: ScrewHereIn) -> ScrewHereOut:
    """Put one screw at a point on a part, into the part right underneath. It finds that part, and the
    shortest usual length that passes all checks of fasten_parts, which makes the joint. For several screws,
    inserts, rivets, hooks or glue, use fasten_parts itself. fasten_remove takes the screw out again."""
    store = ctx.project
    assembly = store.load_assembly()
    instance = next((i for i in assembly.instances if i.id == inp.instance_id), None)
    if instance is None:
        raise NotFound(f"no instance {inp.instance_id!r}", {"known": [i.id for i in assembly.instances]})
    found = surface_spot(part_shape(store, instance.part_id), np.array(inp.point.m_as("mm")))
    if found.kind != "flat" or found.thickness is None:
        raise ValidationFailed("the head of a screw needs a flat face with material behind it")
    matrix = pose(assembly)[instance.id]
    point = (matrix @ [*found.point, 1])[:3]
    way = matrix[:3, :3] @ -found.normal
    into = _underneath(ctx, instance.id, point, way, found.thickness)
    taken = {f.id for f in load_fastenings(store)}
    number = next(n for n in range(1, 10_000) if f"screw-{n}" not in taken)
    problems: list[str] = []
    for n, length in enumerate(_LENGTHS):
        if length <= found.thickness + 1:
            continue
        ctx.check_cancelled()
        ctx.progress(n / len(_LENGTHS), f"trying a screw of {length} mm", record=False)
        wanted = Fastening(
            id=f"screw-{number}",
            method="screw_and_nut" if inp.nut else "screw_in_plastic",
            instances=[instance.id, into],
            points=[mm_vector(np.round(point, 4))],
            direction=[round(float(v), 6) + 0.0 for v in way],
            size=inp.size,
            length=q(length, "mm"),
        )
        try:
            made = fasten_parts(ctx, wanted)
        except ValidationFailed as exc:
            details = exc.details if isinstance(exc.details, dict) else {}
            now = list(details.get("problems") or [exc.message])
            if not problems or len(now) < len(problems):
                problems = now
            continue
        return ScrewHereOut(fastening=made.fastening, into=into, not_checked=made.not_checked)
    raise ValidationFailed("no usual screw fits here", {"problems": problems})


# --- Hollow --------------------------------------------------------------------------------------


class HollowIn(Model):
    part_id: Id
    hollow: Hollow | None = Field(description="Null: solid again")


class HollowOut(Model):
    part_id: Id
    hollow: Hollow | None
    mass: Mass | None


@tool(
    name="cad_hollow_part",
    title="Hollow out",
    read_only=False,
    destructive=True,
    stage=Stage.MECH_DESIGN,
    long_running=True,
)
def cad_hollow_part(ctx: ToolContext, inp: HollowIn) -> HollowOut:
    """Leave only the walls of a part, closed or open at some sides, such as a block that becomes a box
    open at the top. The outside stays as it is. It's done again whenever the part gets other dimensions.
    Holes that are drilled afterwards go through the walls. Rounded edges go round the inside too."""
    store = ctx.project
    if inp.hollow and not 0.4 <= inp.hollow.wall.m_as("mm") <= 200:
        raise ValidationFailed("the walls go from 0.4 to 200 mm")
    if inp.hollow and len(set(inp.hollow.open)) != len(inp.hollow.open):
        raise ValidationFailed("name each open side only once")
    with store.lock("parts"):
        part = store.load_part(inp.part_id)
        _not_bought(part, "it stays as it is")
        if part.piece:
            raise ValidationFailed(f"{part.name} is cut from {part.piece.of!r}; hollow that one out instead")
        if inp.hollow and part.combined and part.combined.written:
            raise ValidationFailed(
                f"hollow out {part.name} before you write on it: take the letters off first"
            )
        made = rebuild(ctx, part, source_of(store, part).model_copy(update={"hollow": inp.hollow}))
    return HollowOut(part_id=part.id, hollow=inp.hollow, mass=made.part.mass)


# --- Mirror --------------------------------------------------------------------------------------


def _is_same_mirrored(shape: Shape, axis: Literal["x", "y", "z"]) -> bool:
    """Stricter than a report on the shape, which overlooks a small hole in a large part."""
    planes = {"x": Plane.YZ, "y": Plane.XZ, "z": Plane.XY}
    turned = Plane(shape.bounding_box().center(), x_dir=planes[axis].x_dir, z_dir=planes[axis].z_dir)
    body: Any = shape
    common: Any = body & mirror(body, about=turned)
    volume = sum(s.volume for s in shape.solids())
    return bool(common) and abs(sum(s.volume for s in common.solids()) - volume) < 0.01 + 1e-7 * volume


def _plain(source: PartSource) -> PartSource:
    """Without the names of its holes, which are new for every copy."""
    return source.model_copy(update={"holes": [h.model_copy(update={"fastening": ""}) for h in source.holes]})


class MirrorIn(Model):
    instance_id: Id
    across: Literal["x", "y", "z"] = Field(
        default="x", description="The direction in which it goes to the other side, in the assembly"
    )
    at: Length | None = Field(
        default=None,
        description="Where the mirror stands on that axis. Left out: at 0, or just beside the part if it is "
        "there itself",
    )


class MirrorOut(Model):
    instance_id: Id
    part_id: Id
    new_part: bool = Field(description="False if the part is symmetrical, so that a turned copy is the same")
    at: Length


@tool(
    name="assembly_mirror_part",
    title="Mirror part",
    read_only=False,
    destructive=False,
    stage=Stage.MECH_DESIGN,
    long_running=True,
)
def assembly_mirror_part(ctx: ToolContext, inp: MirrorIn) -> MirrorOut:
    """Place the mirror image of a part on the other side, such as a right bracket for a left one. A
    symmetrical part is only placed again, turned. Otherwise it becomes a part of its own, whose sizes don't
    follow the first one. Joints and screws aren't copied."""
    store = ctx.project
    with store.lock("parts"):
        assembly = store.load_assembly()
        old = next((i for i in assembly.instances if i.id == inp.instance_id), None)
        if old is None:
            raise NotFound(f"no part {inp.instance_id!r} in the assembly")
        part, shape = store.load_part(old.part_id), part_shape(store, old.part_id)
        k, place = "xyz".index(inp.across), to_matrix(old.transform)
        box = placed(shape, place).bounding_box()
        low, high = tuple(box.min)[k], tuple(box.max)[k]
        at = (
            inp.at.m_as("mm")
            if inp.at
            else (round(high, 3) + _BESIDE_MM if low < -1e-3 and high > 1e-3 else 0.0)
        )
        across = np.eye(4)
        across[k, k], across[k, 3] = -1, 2 * at
        alike = [axis for axis in geometry_report(shape).symmetric_about if _is_same_mirrored(shape, axis)]
        # Two mirrors in a row are a turn. The second one is the part's own symmetry, or its new mirror image.
        own = np.eye(4)
        if alike:
            j = "xyz".index(alike[0])
            middle = shape.bounding_box()
            own[j, j], own[j, 3] = -1, tuple(middle.min)[j] + tuple(middle.max)[j]
            part_id = part.id
        else:
            _not_bought(part, "it can't be made as a mirror image")
            if (
                part.combined
                or part.piece
                or part.snaps
                or any(not h.fastening.startswith(BY_HAND) for h in part.holes)
            ):
                raise ValidationFailed(
                    f"{part.name} is combined, split or joined to another part. Mirror it before that"
                )
            own[0, 0] = -1
            source = source_of(store, part)
            holes = [
                h.model_copy(
                    update={
                        "fastening": f"{BY_HAND}{uuid.uuid4().hex[:8]}",
                        "start": mm_vector(np.array(h.start.m_as("mm")) * (-1, 1, 1)),
                        "end": mm_vector(np.array(h.end.m_as("mm")) * (-1, 1, 1)),
                    }
                )
                for h in part.holes
            ]
            hollow = source.hollow
            if hollow:
                swap: dict[Side, Side] = {"+x": "-x", "-x": "+x"}
                hollow = hollow.model_copy(update={"open": [swap.get(s, s) for s in hollow.open]})
            change = {"mirrored": not source.mirrored, "holes": holes, "hollow": hollow}
            source = source.model_copy(update=change)
            known = {p.id: p for p in store.list_parts()}
            used = live_parts(store)  # also what others are made of, which would change along with it
            taken = {*known, *(i.id for i in assembly.instances)}
            base = f"{part.id[:50]}-mirrored"
            names = [base, *(f"{base}-{m}" for m in range(2, 1000))]
            # Taken back and done again, it is the same part again.
            left = (n for n in names if n in known and n not in used)
            part_id = next((n for n in left if _plain(source_of(store, known[n])) == _plain(source)), None)
            if part_id is None:
                part_id = next(n for n in names if n not in taken)
                made = build_part(ctx, part_id, f"{part.name}, mirrored", source, None)
                ctx.emit("cad.part_created", made.part)
        with store.edit_assembly() as now:
            new = PartInstance(
                id=free_id(now, part_id), part_id=part_id, transform=from_matrix(across @ place @ own)
            )
            now.instances.append(new)
    ctx.emit("assembly.changed", store.load_assembly())
    return MirrorOut(instance_id=new.id, part_id=part_id, new_part=not alike, at=q(at, "mm"))
