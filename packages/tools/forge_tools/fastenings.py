"""Joining parts: screws, inserts, nuts, rivets and glue, with their holes and the proof that they fit."""

import uuid

from forge_core.errors import Conflict, NotFound, ValidationFailed
from forge_core.files import write_text_atomic
from forge_core.schemas import (
    Assembly,
    Gate,
    Id,
    Joint,
    Model,
    Params,
    PartHole,
    PartInstance,
    Proposal,
    SimCheck,
    SimKind,
    SimRun,
    Stage,
    Transform,
    content_hash,
)
from forge_core.store import ProjectStore
from forge_core.units import Quantity
from forge_core.workflow import register_evidence_validator
from forge_mechanical.assembly import pose
from forge_mechanical.fastening import (
    Fastening,
    check_fastening,
    cut_holes,
    frame,
    hardware_for,
    holes_for,
    turn_to,
)
from forge_mechanical.geometry import mm_vector, placed

from forge_tools.mechanical import (
    PartSource,
    UpdatePartIn,
    build_part,
    changed_source,
    mechanical_design_hash,
    part_shape,
    rebuild,
)
from forge_tools.registry import ToolContext, tool
from forge_tools.runs import recorded

FILE = ("mechanical", "fastenings.json")
_KEY = "fastenings"
SPLIT_ENDING = "-split"
"""Of the glued joints between the pieces of a part, which print_split_part makes."""


class Fastenings(Model):
    items: list[Fastening] = []


def load_fastenings(store: ProjectStore) -> list[Fastening]:
    path = store.resolve(*FILE)
    return Fastenings.model_validate_json(path.read_text()).items if path.exists() else []


def save_fastenings(store: ProjectStore, items: list[Fastening]) -> None:
    text = Fastenings(items=items).model_dump_json(indent=2) + "\n"
    write_text_atomic(store.artifact_path(*FILE), text)


def _is_hardware(f: Fastening, instance: str) -> bool:
    kinds = ("screw", "insert", "nut", "rivet")
    return any(instance.startswith(f"{f.id}-{kind}-") for kind in kinds)


def _parts_of(assembly: Assembly, f: Fastening) -> dict[str, str]:
    part_of = {i.id: i.part_id for i in assembly.instances}
    if missing := [i for i in f.instances if i not in part_of]:
        raise NotFound(f"no instance {', '.join(missing)}", {"known": sorted(part_of)})
    return {i: part_of[i] for i in f.instances}


def _set_holes(ctx: ToolContext, part_id: str, holes: list[PartHole]) -> None:
    store = ctx.project
    old = store.load_part(part_id)
    source = changed_source(store, old, UpdatePartIn(part_id=part_id))
    rebuild(ctx, old, source.model_copy(update={"holes": holes}))


class FastenOut(Model):
    fastening: Fastening
    added: list[Id] = []
    not_checked: list[str]


NOT_CHECKED = [
    "How strong the joint is, and how far to tighten it.",
    "Holes come out smaller in a print. Try one joint on a small test piece first.",
]


@tool(
    name="fasten_parts",
    title="Join parts",
    read_only=False,
    destructive=False,
    stage=Stage.MECH_DESIGN,
    long_running=True,
)
def fasten_parts(ctx: ToolContext, inp: Fastening) -> FastenOut:
    """Join parts that lie on each other in the assembly. Cuts the matching holes, places the screws, inserts,
    nuts or rivets, and adds them to the parts list. It refuses, and changes nothing, if a screw is too short
    or comes out, if there is too little material, if the head isn't supported or if no tool can reach it; the
    message says which length fits. The user chooses the way of joining: ask with question_ask. Inserts and
    rivets differ between makers, so ask for the numbers on the package. To change a joint, remove it with
    fasten_remove first."""
    store = ctx.project
    if inp.id.endswith(SPLIT_ENDING):
        raise ValidationFailed(f"ids that end in {SPLIT_ENDING} are for split parts; use another one")
    with store.lock("parts"):
        items = load_fastenings(store)
        if any(f.id == inp.id for f in items):
            raise Conflict(
                f"{inp.id!r} exists already; remove it first with fasten_remove, or use another id"
            )
        assembly = store.load_assembly()
        part_of, poses = _parts_of(assembly, inp), pose(assembly)
        if inp.method != "glue":
            used = [i.part_id for i in assembly.instances]
            if twice := sorted(p for p in part_of.values() if used.count(p) > 1):
                raise ValidationFailed(
                    f"{', '.join(twice)} is in the assembly more than once, so all of them would get holes; "
                    "make a part of its own for this place"
                )
        shapes = {i: part_shape(store, p) for i, p in part_of.items()}
        holes = holes_for(inp, shapes, poses)
        cut = {i: cut_holes(shape, holes[i]) for i, shape in shapes.items()}
        others = {
            i.id: placed(cut.get(i.id) or part_shape(store, i.part_id), poses[i.id])
            for i in assembly.instances
        }
        bad = [f"{c.name}: {c.message}" for c in check_fastening(inp, cut, poses, others) if not c.passed]
        if bad:
            raise ValidationFailed("this joint wouldn't work, so nothing was changed", {"problems": bad})

        for n, (instance, part_id) in enumerate(part_of.items()):
            ctx.check_cancelled()
            ctx.progress(n / len(part_of), f"cutting holes in {instance}")
            if holes[instance]:
                _set_holes(ctx, part_id, [*store.load_part(part_id).holes, *holes[instance]])
        placed_parts = _place_hardware(ctx, inp, shapes, poses)
        with store.edit_assembly() as edited:
            edited.instances += placed_parts
            # So that a screw moves along with the part that it's in.
            edited.joints += [
                Joint(id=f"{i.id}-fixed", kind="fixed", parent=inp.instances[0], child=i.id)
                for i in placed_parts
            ]
        save_fastenings(store, [*items, inp])
    ctx.emit("assembly.changed", store.load_assembly())
    return FastenOut(fastening=inp, added=[i.id for i in placed_parts], not_checked=NOT_CHECKED)


def _place_hardware(ctx: ToolContext, f: Fastening, shapes: dict, poses: dict) -> list[PartInstance]:
    out: list[PartInstance] = []
    turn = turn_to(f.direction)
    for n, point in enumerate(f.points if f.method != "glue" else [], 1):
        # Each point by itself, as they can lie at different heights.
        for piece in hardware_for(f.model_copy(update={"points": [point]}), shapes, poses):
            part_id = f"{f.id}-{piece.kind}"
            if n == 1:
                sizes: Params = {
                    k: v if isinstance(v, str) else Quantity(value=round(v, 4), unit="mm")
                    for k, v in piece.parameters.items()
                }
                size = f.size or (f"{f.rivet.diameter.m_as('mm'):g} mm" if f.rivet else "")
                length = f" x {f.length.m_as('mm'):g} mm" if piece.kind == "screw" and f.length else ""
                source = PartSource(generator=piece.generator, parameters=sizes)
                made = build_part(ctx, part_id, f"{size}{length} {piece.kind}", source, None)
                ctx.emit("cad.part_created", made.part)
            where = (frame(point, f.direction) @ [0, 0, piece.at, 1])[:3].round(5)
            at = Transform(translation=mm_vector(where), rotation=turn)
            out.append(PartInstance(id=f"{part_id}-{n}", part_id=part_id, transform=at))
    return out


class FastenRemoveIn(Model):
    id: Id


@tool(
    name="fasten_remove",
    title="Undo a joint",
    read_only=False,
    destructive=True,
    stage=Stage.MECH_DESIGN,
    long_running=True,
)
def fasten_remove(ctx: ToolContext, inp: FastenRemoveIn) -> FastenOut:
    """Remove a joint made with fasten_parts: its hardware leaves the assembly, and its holes are closed."""
    store = ctx.project
    with store.lock("parts"):
        items = load_fastenings(store)
        found = next((f for f in items if f.id == inp.id), None)
        if found is None:
            raise NotFound(f"no joint {inp.id!r}", {"known": [f.id for f in items]})
        if found.id.endswith(SPLIT_ENDING):
            raise ValidationFailed("this holds the pieces of a split part; use print_join_part")
        for part in store.list_parts():
            kept = [h for h in part.holes if h.fastening != inp.id]
            if len(kept) < len(part.holes):
                _set_holes(ctx, part.id, kept)
        with store.edit_assembly() as edited:
            edited.instances = [i for i in edited.instances if not _is_hardware(found, i.id)]
            edited.joints = [j for j in edited.joints if not (j.child and _is_hardware(found, j.child))]
        save_fastenings(store, [f for f in items if f.id != inp.id])
    ctx.emit("assembly.changed", store.load_assembly())
    return FastenOut(fastening=found, not_checked=[])


class FastenCheckIn(Model):
    title: str = "Joints between the parts"


class FastenCheckOut(Model):
    run: SimRun
    failed: list[str]


@tool(
    name="fasten_check",
    title="Check joints",
    read_only=True,
    destructive=False,
    stage=Stage.MECH_SIM,
    long_running=True,
)
def fasten_check(ctx: ToolContext, inp: FastenCheckIn) -> FastenCheckOut:
    """Check every joint made with fasten_parts on the parts as they are now: length of the screws, holes,
    material around the thread, support of the heads and room for the tool. The final design gate needs it if
    there are any joints. Repeat it after any change to the parts. Strength isn't checked."""
    store = ctx.project
    items = load_fastenings(store)
    if not items:
        raise ValidationFailed("there are no joints yet; make one with fasten_parts")
    assembly = store.load_assembly()
    poses = pose(assembly)
    design_hash = mechanical_design_hash(store)
    run = SimRun(
        id=f"joints-{uuid.uuid4().hex[:10]}",
        kind=SimKind.GEOMETRY,
        title=inp.title,
        inputs_hash=content_hash([design_hash, items]),
        design_hash=design_hash,
        status="running",
        parameters={_KEY: content_hash(items)},
    )
    with recorded(ctx, run):
        shapes = {p: part_shape(store, p) for p in {i.part_id for i in assembly.instances}}
        solids = {i.id: placed(shapes[i.part_id], poses[i.id]) for i in assembly.instances}
        for n, f in enumerate(items):
            ctx.check_cancelled()
            ctx.progress(n / len(items), f"checking {f.id}")
            mine = {i: shapes[p] for i, p in _parts_of(assembly, f).items()}
            others = {i: s for i, s in solids.items() if not _is_hardware(f, i)}
            run.checks += check_fastening(f, mine, poses, others)
            if f.method != "glue" and sum(_is_hardware(f, i) for i in solids) < len(f.points):
                run.checks.append(
                    SimCheck(
                        name=f"{f.id}: every screw or rivet is there",
                        expected=True,
                        actual=False,
                        passed=False,
                        message="Some were removed from the assembly. Undo the joint and make it again.",
                    )
                )
        run.assumptions = [
            *(f"Insert of {f.id}: {f.insert.source}." for f in items if f.insert),
            *(f"Rivet of {f.id}: {f.rivet.source}." for f in items if f.rivet),
            *NOT_CHECKED,
        ]
        if any(f.method == "screw_in_plastic" for f in items):
            run.assumptions.append(
                "Screws in plastic: a hole of 0.8 and a depth of 2 times the thread, as makers of such "
                "screws advise. That advice isn't specific to 3D prints."
            )
    return FastenCheckOut(run=run, failed=[f"{c.name}: {c.message}" for c in run.checks if not c.passed])


def check_joint_evidence(store: ProjectStore, proposal: Proposal, runs: list[SimRun]) -> list[str]:
    items = load_fastenings(store)
    now = (mechanical_design_hash(store), content_hash(items))
    if not items or any((r.design_hash, r.parameters.get(_KEY)) == now for r in runs):
        return []
    return ["the design has joints, so cite a passing fasten_check of the current design"]


register_evidence_validator(Gate.G4, check_joint_evidence)
