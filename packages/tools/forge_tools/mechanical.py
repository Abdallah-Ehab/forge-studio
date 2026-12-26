"""Mechanical tools. Register functions with `@tool` from `forge_tools.registry`."""

import hashlib
import json
import os
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from threading import Event
from typing import Annotated, Any, Literal, NamedTuple

from build123d.topology import Shape
from forge_core.errors import NotFound, ValidationFailed
from forge_core.files import write_text_atomic
from forge_core.schemas import (
    Actuator,
    Assembly,
    Combined,
    EdgeWork,
    Hollow,
    Id,
    ImageRef,
    Joint,
    JointLimits,
    Load,
    Model,
    Params,
    Part,
    PartExports,
    PartHole,
    PartInstance,
    PartSnap,
    Piece,
    RelPath,
    Stage,
    Transform,
    Vec3,
    content_hash,
)
from forge_core.store import ProjectStore
from forge_core.units import Length, LengthVec3, Mass, Quantity
from forge_mechanical.assembly import (
    AssemblyMass,
    InterferenceReport,
    assembly_mass,
    check_interference,
    pose,
    resolve_positions,
    sweep_positions,
    validate_joints,
)
from forge_mechanical.combining import combine
from forge_mechanical.edges import work_edges
from forge_mechanical.fastening import cut_holes
from forge_mechanical.geometry import (
    GlbNode,
    MassProperties,
    bounding_box,
    density_of,
    from_matrix,
    load_shape,
    mass_properties,
    placed,
    save_shape,
    tessellate,
    to_matrix,
    write_assembly_glb,
    write_glb,
    write_step,
    write_stl,
)
from forge_mechanical.hollow import hollow_out, mirrored
from forge_mechanical.imported import open_file
from forge_mechanical.library import GeneratorInfo, generate, list_generators
from forge_mechanical.render import Axis, Body, View, render_views
from forge_mechanical.report import GeometryReport, geometry_report
from forge_mechanical.sandbox import run_script
from forge_mechanical.snaps import shape_snaps
from forge_mechanical.splitting import slab
from forge_mechanical.stdlib import GENERATORS
from forge_mechanical.writing import on_face
from pydantic import Field, FiniteFloat

from forge_tools.registry import ToolContext, tool

INTERFERENCE_FILE = ("mechanical", "sim", "interference.json")


class NoArgs(Model):
    """No arguments."""


# --- Shared helpers -------------------------------------------------------------------------------


def _brep(store: ProjectStore, part_id: str) -> Path:
    return store.artifact_path("mechanical", "exports", f"{part_id}.brep")


def part_shape(store: ProjectStore, part_id: str) -> Shape:
    path = _brep(store, part_id)
    if not path.exists():
        raise NotFound(f"part {part_id!r} has no geometry; create it again")
    return load_shape(path)


def assembly_parts(store: ProjectStore, assembly: Assembly) -> dict[str, Part]:
    return {part_id: store.load_part(part_id) for part_id in sorted({i.part_id for i in assembly.instances})}


def part_data(store: ProjectStore, part: Part) -> dict[str, Any]:
    """Everything that defines a part."""
    data = part.model_dump(mode="json", exclude={"exports", "name"})
    if not part.holes:  # as before parts could have them, so that older evidence stays valid
        del data["holes"]
    if not part.snaps:
        del data["snaps"]
    if not part.edges:
        del data["edges"]
    if not part.hollow:
        del data["hollow"]
    if not part.mirrored:
        del data["mirrored"]
    if part.piece:
        data["whole"] = part_data(store, store.load_part(part.piece.of))
    else:
        del data["piece"]
    if part.combined:
        del data["combined"]["below"], data["combined"]["layers"]
        if not part.combined.written:
            del data["combined"]["written"]
        data["made_of"] = [
            part_data(store, store.load_part(p)) for p in (part.combined.first, part.combined.second)
        ]
    else:
        del data["combined"]
    if part.file:
        data["file"] = hashlib.sha256(store.resolve(part.file).read_bytes()).hexdigest()
    else:
        del data["file"]
    if part.script_path:
        data["script"] = hashlib.sha256(store.resolve(part.script_path).read_bytes()).hexdigest()
    return data


def mechanical_design_hash(store: ProjectStore) -> str:
    """Hash of everything that defines the mechanical design. Exports and names don't affect it."""
    assembly = store.load_assembly()
    parts = {part_id: part_data(store, part) for part_id, part in assembly_parts(store, assembly).items()}
    return content_hash({"assembly": assembly.model_dump(mode="json"), "parts": parts})


# --- Parts ----------------------------------------------------------------------------------------


class PartOut(Model):
    part: Part
    report: GeometryReport
    notes: list[str] = Field(description="What the geometry simplifies and what the mass assumes")


Source = Annotated[
    str | None,
    Field(
        description="build123d script defining build(...) that returns one shape. Length parameters arrive "
        "as floats in mm, angles in degrees. It runs isolated: no network, no files."
    ),
]


class PartSource(Model):
    """What a part is made from."""

    generator: str | None = None
    script: str | None = None
    file: RelPath | None = None
    parameters: Params = Field(default_factory=dict)
    material: str | None = None
    mass: Mass | None = None
    mirrored: bool = False
    edges: list[EdgeWork] = Field(default_factory=list)
    hollow: Hollow | None = None
    holes: list[PartHole] = Field(default_factory=list)
    snaps: list[PartSnap] = Field(default_factory=list)
    piece: Piece | None = Field(default=None, description="Cut from another part, instead of made")
    combined: Combined | None = Field(default=None, description="Made of two other parts")


class Built(NamedTuple):
    shape: Shape
    source: PartSource
    """Complete: with the default parameters and material."""
    properties: MassProperties
    notes: list[str]


_ahead: ContextVar[dict[str, Future[Shape]]] = ContextVar("scripts_ahead", default={})  # noqa: B039


@contextmanager
def scripts_ahead(ctx: ToolContext, scripts: Iterable[str]) -> Iterator[None]:
    """Run these scripts side by side. Inside, `build_shape` takes their shapes. Each runs isolated in its own
    process, which spends most of its time on starting."""

    def run(script: str) -> Shape:
        return run_script(script, {}, cancelled=lambda: stop.is_set() or ctx.cancelled).shape

    stop = Event()
    with ThreadPoolExecutor(max(1, min(3, (os.cpu_count() or 2) - 1))) as pool:
        before = _ahead.set({s: pool.submit(run, s) for s in dict.fromkeys(scripts)})
        try:
            yield
        finally:
            stop.set()  # what still runs isn't needed any more
            _ahead.reset(before)


def build_shape(ctx: ToolContext, source: PartSource) -> Built:
    """Build and measure a part without saving anything."""
    generator, script, parameters = source.generator, source.script, source.parameters
    material, mass = source.material, source.mass
    if [generator, script, source.file, source.piece, source.combined].count(None) != 4:
        raise ValidationFailed("give exactly one of generator and script")
    notes: list[str] = []
    if piece := source.piece:
        low, high = (v.m_as("mm") if v else None for v in (piece.low, piece.high))
        shape = slab(part_shape(ctx.project, piece.of), piece.axis, low, high)
        material = material or "pla"
    elif made := source.combined:
        first, second = part_shape(ctx.project, made.first), part_shape(ctx.project, made.second)
        shape, made = combined_shape(first, second, made)
        source = source.model_copy(update={"combined": made})
        material = material or "pla"
    elif generator:
        shape, parameters = generate(generator, parameters)
        entry = GENERATORS[generator]
        material = material or entry.default_material
        if entry.simplified:
            notes.append(f"Simplified geometry: {entry.simplified}.")
    elif source.file:
        shape, parameters = open_file(ctx.project.resolve(source.file), parameters, lambda: ctx.cancelled)
        material = material or "pla"
    else:
        # Each shape is used once, so that no two parts share it.
        ready = _ahead.get().pop(script or "", None) if not parameters else None
        shape = (
            ready.result()
            if ready
            else run_script(script or "", parameters, cancelled=lambda: ctx.cancelled).shape
        )
        material = material or "pla"
    shape = finished(shape, source)
    density = density_of(material)
    properties = mass_properties(shape, density, mass)
    if mass:
        notes.append("Mass was given; the inertia assumes it is spread evenly through the geometry.")
    else:
        notes.append(f"Mass assumes solid {material} at a nominal {density}.")
    full = source.model_copy(update={"parameters": parameters, "material": material})
    return Built(shape, full, properties, notes)


def combined_shape(first: Shape, second: Shape, made: Combined) -> tuple[Shape, Combined]:
    """The shape, and how it is made now: letters move along with the face that they are on."""
    if made.written:
        on = on_face(
            first,
            second,
            to_matrix(made.place),
            raised=made.way == "join",
            below=made.below,
            layers=made.layers,
        )
        made = made.model_copy(
            update={"place": from_matrix(on.place), "below": on.below, "layers": on.layers}
        )
    places = [to_matrix(t) for t in (made.place, *(i.transform for i in made.also))]
    return combine(first, second, places, made.way, made.gap.m_as("mm")), made


def finished(shape: Shape, source: PartSource) -> Shape:
    """The shape with its rounded edges, hollowed out, with its holes, hooks and slots."""
    shape = work_edges(mirrored(shape) if source.mirrored else shape, source.edges)
    return shape_snaps(cut_holes(hollow_out(shape, source.hollow), source.holes), source.snaps)


def write_part_glb(shape: Shape, part_id: str, path: Path) -> None:
    identity = pose(Assembly(instances=[PartInstance(id="part", part_id=part_id)]))["part"]
    write_glb({part_id: tessellate(shape)}, [GlbNode(part_id, identity)], path)


def build_part(
    ctx: ToolContext, part_id: str, name: str, source: PartSource, component_id: str | None
) -> PartOut:
    """Build, measure and save a part."""
    shape, source, properties, notes = build_shape(ctx, source)
    ctx.check_cancelled()
    store = ctx.project
    script_path = None
    if source.script is not None:
        path = store.artifact_path("mechanical", "parts", f"{part_id}.py")
        write_text_atomic(path, source.script)
        script_path = store.relative(path)
    save_shape(shape, _brep(store, part_id))
    glb = store.artifact_path("mechanical", "exports", f"{part_id}.glb")
    write_part_glb(shape, part_id, glb)
    part = Part(
        id=part_id,
        name=name,
        script_path=script_path,
        generator=source.generator,
        file=source.file,
        component_id=component_id,
        parameters=source.parameters,
        material=source.material,
        mass=properties.mass,
        center_of_mass=properties.center_of_mass,
        inertia=properties.inertia,
        bounding_box=bounding_box(shape),
        mirrored=source.mirrored,
        edges=source.edges,
        hollow=source.hollow,
        holes=source.holes,
        snaps=source.snaps,
        piece=source.piece,
        combined=source.combined,
        exports=PartExports(glb=store.relative(glb)),
    )
    store.save_part(part)
    return PartOut(part=part, report=geometry_report(shape), notes=notes)


class GeneratorsOut(Model):
    generators: list[GeneratorInfo]


@tool(
    name="cad_list_generators",
    title="List standard parts",
    read_only=True,
    destructive=False,
    requires_project=False,
    recorded=False,
)
def cad_list_generators(ctx: ToolContext, inp: NoArgs) -> GeneratorsOut:
    """List the standard-library part generators (gears, pulleys, bearings, fasteners, motor envelopes,
    brackets, plates, extrusions) with their parameters, defaults, placement and simplifications."""
    return GeneratorsOut(generators=list_generators())


class CreatePartIn(Model):
    part_id: Id
    name: str
    generator: str | None = Field(default=None, description="Name from cad_list_generators")
    script: Source = None
    parameters: Params = Field(default_factory=dict)
    material: str | None = Field(default=None, description="Sets the density used for mass")
    mass: Mass | None = Field(default=None, description="Known mass, instead of computing it")
    component_id: Id | None = Field(default=None, description="Parts-library entry this part represents")


@tool(
    name="cad_create_part",
    title="Create part",
    read_only=False,
    destructive=False,
    stage=Stage.MECH_DESIGN,
    long_running=True,
)
def cad_create_part(ctx: ToolContext, inp: CreatePartIn) -> PartOut:
    """Create a parametric part from a standard generator or a build123d script. Returns the part with its
    mass properties and a geometric report. It does not place the part in the assembly."""
    try:
        ctx.project.load_part(inp.part_id)
    except NotFound:
        pass
    else:
        raise ValidationFailed(f"part {inp.part_id!r} already exists; use cad_update_part")
    out = build_part(
        ctx,
        inp.part_id,
        inp.name,
        PartSource(
            generator=inp.generator,
            script=inp.script,
            parameters=inp.parameters,
            material=inp.material,
            mass=inp.mass,
        ),
        inp.component_id,
    )
    ctx.emit("cad.part_created", out.part)
    return out


class UpdatePartIn(Model):
    part_id: Id
    name: str | None = None
    generator: str | None = Field(default=None, description="Switch to this generator")
    script: Source = None
    parameters: Params = Field(default_factory=dict, description="Merged into the current parameters")
    material: str | None = None
    mass: Mass | None = None


@tool(
    name="cad_update_part",
    title="Update part",
    read_only=False,
    destructive=True,
    stage=Stage.MECH_DESIGN,
    long_running=True,
)
def cad_update_part(ctx: ToolContext, inp: UpdatePartIn) -> PartOut:
    """Change a part's parameters, script, generator, material or mass, and rebuild it. Fields left out keep
    their value, including a mass that was given earlier. Every instance of the part changes. Returns the
    same as cad_create_part."""
    store = ctx.project
    # The user and an agent can change the same part, and neither may undo what the other just did.
    with store.lock("parts"):
        old = store.load_part(inp.part_id)
        refuse_piece(store, old)
        return rebuild(ctx, old, changed_source(store, old, inp), inp.name)


def refuse_piece(store: ProjectStore, part: Part) -> None:
    if part.piece:
        whole = whole_of(store, part)
        raise ValidationFailed(
            f"{part.name} is cut from {whole.name}, so change the part {whole.id!r}: its pieces follow"
        )


def whole_of(store: ProjectStore, part: Part) -> Part:
    """The part that a piece was cut from, also through several splits. Any other part is its own whole."""
    while part.piece:
        part = store.load_part(part.piece.of)
    return part


# Looks at a part that is about to be made anew, may refuse, and returns what to do after it was saved.
Follow = Callable[[ToolContext, Part, PartSource], Callable[[], None] | None]
followers: list[Follow] = []
# Looks at the new shape of a part that is made of others, before anything is saved, and may refuse.
shape_checks: list[Callable[[ToolContext, Part, Shape], None]] = []
# Called after an instance was moved, with its id and its old and new pose.
move_followers: list[Callable[[ToolContext, str, Transform, Transform], None]] = []


def rebuild(ctx: ToolContext, old: Part, source: PartSource, name: str | None = None) -> PartOut:
    """Make an existing part anew from `source`. The caller holds the lock "parts"."""
    after = [follow(ctx, old, source) for follow in followers]
    out = build_part(ctx, old.id, name or old.name, source, old.component_id)
    ctx.emit("cad.part_updated", out.part)
    for job in after:
        if job:
            job()
    return out


def changed_source(store: ProjectStore, old: Part, inp: UpdatePartIn) -> PartSource:
    """What the part is made from after the change."""
    if inp.generator and inp.script:
        raise ValidationFailed("give at most one of generator and script")
    generator, script, file = old.generator, None, old.file
    if old.script_path:
        script = store.resolve(old.script_path).read_text()
    if inp.generator:
        generator, script, file = inp.generator, None, None
    elif inp.script:
        generator, script, file = None, inp.script, None
    # Another generator has other parameters, so the old ones only carry over if the source stays.
    keep = old.parameters if generator == old.generator and file == old.file else {}
    return PartSource(
        generator=generator,
        script=script,
        file=file,
        parameters={**keep, **inp.parameters},
        material=inp.material or old.material,
        mass=inp.mass or given_mass(store, old),
        mirrored=old.mirrored,
        edges=old.edges,
        hollow=old.hollow,
        holes=old.holes,
        snaps=old.snaps,
        piece=None if generator or script or file else old.piece,
        combined=None if generator or script or file else old.combined,
    )


def source_of(store: ProjectStore, part: Part) -> PartSource:
    """What the part is made from now."""
    return changed_source(store, part, UpdatePartIn(part_id=part.id))


def given_mass(store: ProjectStore, part: Part) -> Quantity | None:
    """The part's mass if it was given rather than computed from its material."""
    if part.mass is None or part.material is None:
        return part.mass
    computed = mass_properties(part_shape(store, part.id), density_of(part.material)).mass.m_as("g")
    return None if abs(part.mass.m_as("g") - computed) < 1e-6 * computed else part.mass


class PartRef(Model):
    part_id: Id


class GetPartOut(Model):
    part: Part
    script: str | None
    report: GeometryReport


@tool(name="cad_get_part", title="Get part", read_only=True, destructive=False)
def cad_get_part(ctx: ToolContext, inp: PartRef) -> GetPartOut:
    """Return a part, its script if it has one, and a structured report of its geometry: size, volume,
    holes with diameters and positions, bosses and symmetry."""
    part = ctx.project.load_part(inp.part_id)
    script = ctx.project.resolve(part.script_path).read_text() if part.script_path else None
    return GetPartOut(part=part, script=script, report=geometry_report(part_shape(ctx.project, part.id)))


# --- Views and exports ----------------------------------------------------------------------------


class RenderIn(Model):
    part_id: Id | None = Field(default=None, description="A single part; leave out for the assembly")
    views: Annotated[list[View], Field(min_length=1, max_length=8)] = Field(
        default_factory=lambda: ["iso", "front", "top", "section"]
    )
    section_axis: Axis = "x"
    section_at: Length | None = Field(default=None, description="Plane position; default is the middle")
    joint_positions: dict[str, Quantity] = Field(default_factory=dict, description="Pose of the assembly")


class RenderedBody(Model):
    id: str
    part_id: Id
    report: GeometryReport = Field(description="In assembly coordinates")


class RenderOut(Model):
    images: list[ImageRef]
    bodies: list[RenderedBody]


@tool(name="cad_render_views", title="Render views", read_only=True, destructive=False, long_running=True)
def cad_render_views(ctx: ToolContext, inp: RenderIn) -> RenderOut:
    """Render PNG views of one part or of the assembly, with axes and a scale bar, plus a structured
    geometric report of the same bodies for models that can't see images. Section views show cut material
    in red. The front view looks along +Y, the right view along -X."""
    store = ctx.project
    if inp.part_id:
        store.load_part(inp.part_id)
        assembly = Assembly(instances=[PartInstance(id=inp.part_id, part_id=inp.part_id)])
    else:
        assembly = store.load_assembly()
    shapes = {p: part_shape(store, p) for p in {i.part_id for i in assembly.instances}}
    matrices = pose(assembly, resolve_positions(assembly, inp.joint_positions))
    bodies = [Body(i.id, shapes[i.part_id], matrices[i.id]) for i in assembly.instances]
    prefix = f"part_{inp.part_id}" if inp.part_id else "assembly"
    paths = render_views(
        bodies,
        inp.views,
        store.artifact_path("mechanical", "exports", "views", "x").parent,
        prefix,
        section_axis=inp.section_axis,
        section_at=inp.section_at.m_as("mm") if inp.section_at else None,
    )
    ctx.check_cancelled()
    return RenderOut(
        images=[ImageRef(path=store.relative(p), caption=f"{prefix}, {v} view") for v, p in paths.items()],
        bodies=[
            RenderedBody(id=i.id, part_id=i.part_id, report=geometry_report(placed(b.shape, b.matrix)))
            for i, b in zip(assembly.instances, bodies, strict=True)
        ],
    )


class ExportIn(Model):
    part_ids: list[Id] | None = Field(default=None, description="Default: every part of the project")
    formats: Annotated[list[Literal["step", "stl", "glb"]], Field(min_length=1)] = Field(
        default_factory=lambda: ["step", "stl"]
    )
    assembly_glb: bool = Field(default=False, description="Also write the assembly as one GLB")


class ExportOut(Model):
    files: list[RelPath]


@tool(name="cad_export", title="Export CAD files", read_only=True, destructive=False, long_running=True)
def cad_export(ctx: ToolContext, inp: ExportIn) -> ExportOut:
    """Write STEP (mm), STL (mm) or GLB (metres, Y-up) files for parts, and optionally one GLB of the whole
    assembly with part and instance ids. Returns the file paths. It does not change the design."""
    store = ctx.project
    ids = inp.part_ids if inp.part_ids is not None else [p.id for p in store.list_parts()]
    files: list[str] = []
    for n, part_id in enumerate(ids):
        ctx.check_cancelled()
        ctx.progress(n / max(len(ids), 1), f"exporting {part_id}")
        part, shape = store.load_part(part_id), part_shape(store, part_id)
        for kind in dict.fromkeys(inp.formats):
            path = store.artifact_path("mechanical", "exports", f"{part_id}.{kind}")
            if kind == "step":
                write_step(shape, path)
            elif kind == "stl":
                write_stl(shape, path)
            setattr(part.exports, kind, store.relative(path))  # the GLB exists since the part was built
            files.append(store.relative(path))
        store.save_part(part)
    if inp.assembly_glb:
        assembly = store.load_assembly()
        shapes = {p: part_shape(store, p) for p in {i.part_id for i in assembly.instances}}
        path = store.artifact_path("mechanical", "exports", "assembly", "assembly.glb")
        write_assembly_glb(assembly, shapes, path)
        files.append(store.relative(path))
    return ExportOut(files=files)


# --- Assembly -------------------------------------------------------------------------------------


class AssemblyEditOut(Model):
    """What the assembly holds after an edit. Use assembly_get for the details."""

    instances: list[Id]
    joints: list[Id]
    actuators: list[Id]
    loads: list[Id]


class AssemblyInfoOut(Model):
    assembly: Assembly
    parts: list[Part]
    mass: AssemblyMass | None


def _check(assembly: Assembly) -> None:
    """Validate the edited assembly before it is saved."""
    validate_joints(Assembly.model_validate(assembly.model_dump()))


def _saved(ctx: ToolContext) -> AssemblyEditOut:
    a = ctx.project.load_assembly()
    ctx.emit("assembly.changed", a)
    return AssemblyEditOut(
        instances=[x.id for x in a.instances],
        joints=[x.id for x in a.joints],
        actuators=[x.id for x in a.actuators],
        loads=[x.id for x in a.loads],
    )


def _find[T: PartInstance | Joint | Actuator | Load](items: list[T], item_id: str, what: str) -> T:
    for item in items:
        if item.id == item_id:
            return item
    raise NotFound(f"no {what} {item_id!r}", {"known": [i.id for i in items]})


@tool(name="assembly_get", title="Get assembly", read_only=True, destructive=False)
def assembly_get(ctx: ToolContext, inp: NoArgs) -> AssemblyInfoOut:
    """Return the assembly (instances, joints, actuators, loads), the parts it uses, and its total mass and
    centre of mass, with and without payload loads."""
    assembly = ctx.project.load_assembly()
    parts = assembly_parts(ctx.project, assembly)
    mass = assembly_mass(assembly, parts) if assembly.instances else None
    return AssemblyInfoOut(assembly=assembly, parts=list(parts.values()), mass=mass)


@tool(
    name="assembly_add_part",
    title="Add part to assembly",
    read_only=False,
    destructive=False,
    stage=Stage.MECH_DESIGN,
)
def assembly_add_part(ctx: ToolContext, inp: PartInstance) -> AssemblyEditOut:
    """Place an instance of a part. The transform is its pose in assembly coordinates (Z up) with every
    joint at 0. The same part can be placed several times under different instance ids."""
    ctx.project.load_part(inp.part_id)
    with ctx.project.edit_assembly() as assembly:
        assembly.instances.append(inp)
        _check(assembly)
    return _saved(ctx)


def free_id(assembly: Assembly, wanted: Id) -> Id:
    """An id for a new instance: this one, or with a number behind it."""
    taken, number, found = {i.id for i in assembly.instances}, 1, wanted
    while found in taken:
        number += 1
        found = f"{wanted}-{number}"
    return found


class MovePartIn(Model):
    instance_id: Id
    transform: Transform


@tool(
    name="assembly_move_part",
    title="Move part",
    read_only=False,
    destructive=True,
    stage=Stage.MECH_DESIGN,
)
def assembly_move_part(ctx: ToolContext, inp: MovePartIn) -> AssemblyEditOut:
    """Replace the pose of one instance. Joints keep their own position, and other instances stay. The hooks
    and slots of a snap-fit are made again to match."""
    with ctx.project.edit_assembly() as assembly:
        moved = _find(assembly.instances, inp.instance_id, "instance")
        before, moved.transform = moved.transform, inp.transform
        _check(assembly)
    for follow in move_followers:
        follow(ctx, inp.instance_id, before, inp.transform)
    return _saved(ctx)


@tool(
    name="assembly_add_joint",
    title="Add joint",
    read_only=False,
    destructive=False,
    stage=Stage.MECH_DESIGN,
)
def assembly_add_joint(ctx: ToolContext, inp: Joint) -> AssemblyEditOut:
    """Connect two instances with a fixed, revolute or prismatic joint, or couple two existing joints with a
    gear, belt or screw. Origin and axis are in assembly coordinates with every joint at 0. The joints must
    form a tree: an instance can be the child of one joint only."""
    with ctx.project.edit_assembly() as assembly:
        assembly.joints.append(inp)
        _check(assembly)
    return _saved(ctx)


class UpdateJointIn(Model):
    id: Id
    origin: LengthVec3 | None = Field(
        default=None, description="Point on the axis, in assembly coordinates with every joint at 0"
    )
    axis: Vec3 | None = Field(default=None, description="Unit vector, in the same coordinates")
    limits: JointLimits | None = None
    damping: Quantity | None = None
    friction: Quantity | None = Field(default=None, description="Dry friction torque or force")
    ratio: FiniteFloat | None = Field(default=None, description="gear, belt")
    lead: Length | None = Field(default=None, description="screw")
    backlash: Quantity | None = Field(default=None, description="Couplings")
    efficiency: Annotated[float, Field(gt=0, le=1)] | None = None
    clear: list[Literal["limits", "damping", "friction", "backlash"]] = Field(
        default_factory=list, description="Values to remove, because one that is left out stays as it is"
    )


class UpdateJointOut(Model):
    joint: Joint


@tool(
    name="assembly_update_joint",
    title="Change joint",
    read_only=False,
    destructive=True,
    stage=Stage.MECH_DESIGN,
)
def assembly_update_joint(ctx: ToolContext, inp: UpdateJointIn) -> UpdateJointOut:
    """Change the position, axis, limits, friction or coupling values of a joint, keeping its actuator and
    everything left out. Returns the whole joint. It moves no parts: use assembly_move_part for those. To
    connect other instances, remove the joint and add a new one."""
    changes = {
        n: v
        for n in type(inp).model_fields
        if n not in ("id", "clear") and (v := getattr(inp, n)) is not None
    }
    if both := sorted(set(changes) & set(inp.clear)):
        raise ValidationFailed(f"both given and cleared: {', '.join(both)}")
    if not changes and not inp.clear:
        raise ValidationFailed("give something to change")
    with ctx.project.edit_assembly() as assembly:
        joint = _find(assembly.joints, inp.id, "joint")
        for name, value in (changes | dict.fromkeys(inp.clear)).items():
            setattr(joint, name, value)
        _check(assembly)
    _saved(ctx)
    return UpdateJointOut(joint=joint)


@tool(
    name="assembly_set_actuator",
    title="Set actuator",
    read_only=False,
    destructive=True,
    stage=Stage.MECH_DESIGN,
)
def assembly_set_actuator(ctx: ToolContext, inp: Actuator) -> AssemblyEditOut:
    """Add an actuator to a joint, or replace the one with the same id, e.g. with another motor or gear
    ratio. Torque and speed are at the motor shaft, before gear_ratio."""
    with ctx.project.edit_assembly() as assembly:
        assembly.actuators = [a for a in assembly.actuators if a.id != inp.id] + [inp]
        if [a.joint_id for a in assembly.actuators].count(inp.joint_id) > 1:
            raise ValidationFailed(f"joint {inp.joint_id!r} already has another actuator")
        joint = _find(assembly.joints, inp.joint_id, "joint")
        if joint.kind not in ("revolute", "prismatic"):
            raise ValidationFailed(f"joint {joint.id!r} is {joint.kind}, so it can't be actuated")
        _check(assembly)
    return _saved(ctx)


@tool(
    name="assembly_set_load",
    title="Set load",
    read_only=False,
    destructive=True,
    stage=Stage.MECH_DESIGN,
)
def assembly_set_load(ctx: ToolContext, inp: Load) -> AssemblyEditOut:
    """Add a payload mass, force or torque to an instance, or replace the load with the same id."""
    with ctx.project.edit_assembly() as assembly:
        assembly.loads = [x for x in assembly.loads if x.id != inp.id] + [inp]
        _check(assembly)
    return _saved(ctx)


class RemoveIn(Model):
    kind: Literal["instance", "joint", "actuator", "load"]
    id: Id


@tool(
    name="assembly_remove",
    title="Remove from assembly",
    read_only=False,
    destructive=True,
    stage=Stage.MECH_DESIGN,
)
def assembly_remove(ctx: ToolContext, inp: RemoveIn) -> AssemblyEditOut:
    """Remove an instance, joint, actuator or load, along with everything that refers to it. The part itself
    stays in the project."""
    with ctx.project.edit_assembly() as a:
        items = {"instance": a.instances, "joint": a.joints, "actuator": a.actuators, "load": a.loads}
        _find(items[inp.kind], inp.id, inp.kind)
        if inp.kind == "actuator":
            a.actuators = [x for x in a.actuators if x.id != inp.id]
        elif inp.kind == "load":
            a.loads = [x for x in a.loads if x.id != inp.id]
        else:
            gone = {inp.id} if inp.kind == "joint" else set()
            if inp.kind == "instance":
                a.instances = [x for x in a.instances if x.id != inp.id]
                a.loads = [x for x in a.loads if x.instance_id != inp.id]
                gone |= {j.id for j in a.joints if inp.id in (j.parent, j.child)}
            gone |= {j.id for j in a.joints if {j.driver_joint_id, j.driven_joint_id} & gone}
            a.joints = [x for x in a.joints if x.id not in gone]
            a.actuators = [x for x in a.actuators if x.joint_id not in gone]
        _check(a)
    return _saved(ctx)


class InterferenceIn(Model):
    sweep_steps: Annotated[int, Field(ge=1, le=37)] = Field(
        default=7, description="Poses per limited joint, moved one at a time; 1 checks the home pose only"
    )
    poses: Annotated[list[dict[Id, Quantity]], Field(max_length=200)] = Field(
        default_factory=list,
        description="More poses to check, with several joints away from home at once: the position of each",
    )
    ignore_pairs: list[Annotated[list[Id], Field(min_length=2, max_length=2)]] = Field(
        default_factory=list, description="Instance pairs that overlap on purpose, e.g. a press fit"
    )
    min_clearance: Length | None = Field(default=None, description="Also list pairs closer than this")


class InterferenceOut(Model):
    report: InterferenceReport
    design_hash: str


@tool(
    name="assembly_check_interference",
    title="Check interference",
    read_only=True,
    destructive=False,
    long_running=True,
)
def assembly_check_interference(ctx: ToolContext, inp: InterferenceIn) -> InterferenceOut:
    """Intersect every pair of instances, at home and through each joint's range. Returns the overlapping
    pairs with volume, position and pose. Joints move one at a time, so collisions that need two joints
    away from home are only found in the `poses` that you give. The result is kept as evidence for the final
    design gate."""
    store = ctx.project
    assembly = store.load_assembly()
    if not assembly.instances:
        raise ValidationFailed("the assembly is empty")
    design_hash = mechanical_design_hash(store)
    shapes = {p: part_shape(store, p) for p in {i.part_id for i in assembly.instances}}

    def on_pose(done: int, total: int) -> None:
        ctx.check_cancelled()
        ctx.progress(done / total, f"pose {done} of {total}")

    report = check_interference(
        assembly,
        shapes,
        poses=[*sweep_positions(assembly, inp.sweep_steps), *inp.poses],
        ignore=[(a, b) for a, b in inp.ignore_pairs],
        min_clearance=inp.min_clearance,
        on_pose=on_pose,
    )
    out = InterferenceOut(report=report, design_hash=design_hash)
    write_text_atomic(store.artifact_path(*INTERFERENCE_FILE), out.model_dump_json(indent=2) + "\n")
    return out


def load_interference(store: ProjectStore) -> InterferenceOut | None:
    """The last interference check, if any."""
    path = store.resolve(*INTERFERENCE_FILE)
    return InterferenceOut.model_validate(json.loads(path.read_text())) if path.exists() else None
