"""Joining parts: screws, inserts, nuts, rivets, glue and snap-fits, with their holes, hooks and slots, and
the proof that they fit."""

import uuid
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar

import numpy as np
from build123d.topology import Shape
from forge_core.errors import Conflict, NotFound, ValidationFailed
from forge_core.files import write_text_atomic
from forge_core.schemas import (
    Assembly,
    Gate,
    Id,
    Joint,
    MaterialProfile,
    Model,
    Params,
    Part,
    PartHole,
    PartInstance,
    PartPrinting,
    PartSnap,
    PrintPlan,
    Proposal,
    SimCheck,
    SimKind,
    SimRun,
    Stage,
    Transform,
    Vec3,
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
from forge_mechanical.geometry import mm_vector, placed, to_matrix
from forge_mechanical.snaps import (
    FORMULA_SOURCE,
    SnapMaterial,
    check_snaps,
    not_checked,
    shape_snaps,
    snaps_for,
)

from forge_tools.mechanical import (
    PartSource,
    UpdatePartIn,
    build_part,
    changed_source,
    followers,
    mechanical_design_hash,
    move_followers,
    part_shape,
    rebuild,
)
from forge_tools.print_profiles import all_profiles, is_preset
from forge_tools.printing import is_printed, suggested_down
from forge_tools.registry import ToolContext, tool
from forge_tools.runs import recorded

FILE = ("mechanical", "fastenings.json")
_KEY = "fastenings"
SPLIT_ENDING = "-split"
BY_HAND = "by-hand-"
"""How the names of holes begin that somebody drilled, and that belong to no joint."""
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


def set_cuts(ctx: ToolContext, part_id: str, holes: list[PartHole], snaps: list[PartSnap]) -> None:
    store = ctx.project
    old = store.load_part(part_id)
    source = changed_source(store, old, UpdatePartIn(part_id=part_id))
    rebuild(ctx, old, source.model_copy(update={"holes": holes, "snaps": snaps}))


# --- Snap-fits ------------------------------------------------------------------------------------


_busy: ContextVar[bool] = ContextVar("changing_joints", default=False)


@contextmanager
def _changing() -> Iterator[None]:
    """While a joint is made or undone, its parts are rebuilt one by one. Nothing may be fitted in between."""
    token = _busy.set(True)
    try:
        yield
    finally:
        _busy.reset(token)


def print_material(plan: PrintPlan, part_id: str, designed: str | None) -> MaterialProfile | None:
    """What a printed part is made of: as chosen for the project, or else the preset for the material that the
    part was designed in."""
    chosen = (plan.parts.get(part_id) or PartPrinting()).material or plan.material
    presets = {m.id: m for m in all_profiles().materials if is_preset(m.id)}
    if chosen is None:
        return presets.get((designed or "pla").lower())
    if chosen.yield_strain is None and chosen.origin == "preset":  # copied before Forge knew this number
        return presets.get(chosen.id, chosen)
    return chosen


def snap_numbers(profile: MaterialProfile) -> SnapMaterial:
    unsure = " (unverified)" if "yield_strain" in profile.unverified else ""
    return SnapMaterial(
        name=profile.name,
        min_wall=profile.min_wall.m_as("mm"),
        yield_strain=profile.yield_strain.m_as("%") if profile.yield_strain else None,
        source=(profile.yield_strain_source or "source not given") + unsure,
    )


def _snap_profile(store: ProjectStore, f: Fastening, part_of: Mapping[str, str]) -> MaterialProfile | None:
    plan, part = store.load_print_plan(), store.load_part(part_of[f.instances[0]])
    return print_material(plan, part.id, part.material) if is_printed(plan, part) else None


def _standing(store: ProjectStore, f: Fastening, part_of: Mapping[str, str], poses: Mapping) -> bool | None:
    """Whether the arms of the hooks point up or down in the suggested print position."""
    part = store.load_part(part_of[f.instances[0]])
    if not is_printed(store.load_print_plan(), part):
        return None
    down = suggested_down(store, part, _snap_profile(store, f, part_of))
    arm = np.linalg.inv(poses[f.instances[0]])[:3, :3] @ np.array(f.direction, float)
    return bool(abs(down @ arm) > 0.7)


def _limits(store: ProjectStore, f: Fastening, part_of: Mapping[str, str], poses: Mapping) -> list[str]:
    """What isn't checked about a joint."""
    if f.method != "snap_fit":
        return NOT_CHECKED
    profile = _snap_profile(store, f, part_of)
    numbers = snap_numbers(profile) if profile else None
    return [*not_checked(f, numbers, _standing(store, f, part_of, poses)), PRINT_FIRST]


def _fit_again(ctx: ToolContext, part_id: str) -> None:
    """Make hooks and slots anew if the parts that they join have changed or moved. The caller holds the lock
    "parts"."""
    store = ctx.project
    if _busy.get():
        return
    items = [f for f in load_fastenings(store) if f.method == "snap_fit"]
    assembly = store.load_assembly()
    part_of = {i.id: i.part_id for i in assembly.instances}
    items = [f for f in items if set(f.instances) <= part_of.keys()]
    items = [f for f in items if part_id in {part_of[i] for i in f.instances}]
    if not items:
        return
    poses = pose(assembly)
    with _changing():
        for f in items:
            try:
                wanted = snaps_for(f, {i: part_shape(store, part_of[i]) for i in f.instances}, poses)
            except ValidationFailed:
                continue  # they don't meet any more, or not yet; fasten_check says so
            for instance, snaps in wanted.items():
                part = store.load_part(part_of[instance])
                if [s for s in part.snaps if s.fastening == f.id] != snaps:
                    others = [s for s in part.snaps if s.fastening != f.id]
                    set_cuts(ctx, part.id, part.holes, [*others, *snaps])


def _follow_part(ctx: ToolContext, old: Part, source: PartSource) -> Callable[[], None]:
    return lambda: _fit_again(ctx, old.id)


def _follow_move(ctx: ToolContext, instance: str, before: Transform, after: Transform) -> None:
    store = ctx.project
    if not any(f.method == "snap_fit" and instance in f.instances for f in load_fastenings(store)):
        return
    way = to_matrix(after) @ np.linalg.inv(to_matrix(before))
    with store.lock("parts"):
        items = load_fastenings(store)
        for f in items:
            if f.snap and f.instances[0] == instance:  # its hooks go along
                f.points = [mm_vector((way @ [*p.m_as("mm"), 1])[:3].round(5)) for p in f.points]
                f.direction = _turned(way, f.direction)
                f.snap.toward = [_turned(way, v) for v in f.snap.toward]
        save_fastenings(store, items)
        part_of = {i.id: i.part_id for i in store.load_assembly().instances}
        _fit_again(ctx, part_of[instance])


def _turned(way: np.ndarray, direction: Vec3) -> Vec3:
    return [float(v) + 0.0 for v in (way[:3, :3] @ direction).round(6)]


followers.append(_follow_part)
move_followers.append(_follow_move)


def _check(
    store: ProjectStore,
    f: Fastening,
    shapes: Mapping[str, Shape],
    poses: Mapping[str, np.ndarray],
    others: Mapping[str, Shape],
    part_of: Mapping[str, str],
) -> list[SimCheck]:
    if f.method != "snap_fit":
        return check_fastening(f, shapes, poses, others)
    profile = _snap_profile(store, f, part_of)
    return check_snaps(f, shapes, poses, others, snap_numbers(profile) if profile else None)


# --- Tools ----------------------------------------------------------------------------------------


class FastenOut(Model):
    fastening: Fastening
    added: list[Id] = []
    not_checked: list[str]


PRINT_FIRST = "Holes come out smaller in a print. Try one joint on a small test piece first."
NOT_CHECKED = ["How strong the joint is, and how far to tighten it.", PRINT_FIRST]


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
    fasten_remove first.

    For a snap_fit, give `snap`: hooks grow from the first part, and slots are cut through a flat wall of
    the second. It refuses hooks that would stretch too far for the material, are too thin to print, or
    have no room to bend, and says which arm length works. Afterwards hooks and slots follow when you
    change or move the parts. Tell the user what `not_checked` says, above all about the print direction."""
    store = ctx.project
    if inp.id.endswith(SPLIT_ENDING) or inp.id.startswith(BY_HAND):
        raise ValidationFailed(f"ids like {inp.id!r} have a meaning of their own; use another one")
    with store.lock("parts"):
        items = load_fastenings(store)
        if any(f.id == inp.id for f in items):
            raise Conflict(
                f"{inp.id!r} exists already; remove it first with fasten_remove, or use another id"
            )
        assembly = store.load_assembly()
        part_of, poses = _parts_of(assembly, inp), pose(assembly)
        if len(set(part_of.values())) < len(part_of) and inp.method == "snap_fit":
            raise ValidationFailed("the hooks and the slots have to be in two different parts")
        if inp.method != "glue":
            used = [i.part_id for i in assembly.instances]
            if twice := sorted(p for p in part_of.values() if used.count(p) > 1):
                raise ValidationFailed(
                    f"{', '.join(twice)} is in the assembly more than once, so all of them would change; "
                    "make a part of its own for this place"
                )
        shapes = {i: part_shape(store, p) for i, p in part_of.items()}
        holes = holes_for(inp, shapes, poses)
        snaps = snaps_for(inp, shapes, poses)
        cut = {i: shape_snaps(cut_holes(shape, holes[i]), snaps[i]) for i, shape in shapes.items()}
        others = {
            i.id: placed(cut.get(i.id) or part_shape(store, i.part_id), poses[i.id])
            for i in assembly.instances
        }
        bad = [
            f"{c.name}: {c.message}" for c in _check(store, inp, cut, poses, others, part_of) if not c.passed
        ]
        if bad:
            raise ValidationFailed("this joint wouldn't work, so nothing was changed", {"problems": bad})

        with _changing():
            for n, (instance, part_id) in enumerate(part_of.items()):
                ctx.check_cancelled()
                ctx.progress(n / len(part_of), f"changing {instance}")
                if holes[instance] or snaps[instance]:
                    old = store.load_part(part_id)
                    set_cuts(ctx, part_id, [*old.holes, *holes[instance]], [*old.snaps, *snaps[instance]])
        placed_parts = _place_hardware(ctx, inp, shapes, poses)
        with store.edit_assembly() as edited:
            edited.instances += placed_parts
            # So that a screw moves along with the part that it's in.
            edited.joints += [
                Joint(id=f"{i.id}-fixed", kind="fixed", parent=inp.instances[0], child=i.id)
                for i in placed_parts
            ]
        save_fastenings(store, [*items, inp])
        limits = _limits(store, inp, part_of, poses)
    ctx.emit("assembly.changed", store.load_assembly())
    return FastenOut(fastening=inp, added=[i.id for i in placed_parts], not_checked=limits)


def _place_hardware(ctx: ToolContext, f: Fastening, shapes: dict, poses: dict) -> list[PartInstance]:
    out: list[PartInstance] = []
    turn = turn_to(f.direction)
    for n, point in enumerate(f.points if f.method not in ("glue", "snap_fit") else [], 1):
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
    """Remove a joint made with fasten_parts: its hardware leaves the assembly, its holes and slots are
    closed, and its hooks disappear."""
    store = ctx.project
    with store.lock("parts"):
        items = load_fastenings(store)
        found = next((f for f in items if f.id == inp.id), None)
        if found is None:
            raise NotFound(f"no joint {inp.id!r}", {"known": [f.id for f in items]})
        if found.id.endswith(SPLIT_ENDING):
            raise ValidationFailed("this holds the pieces of a split part; use print_join_part")
        with _changing():
            for part in store.list_parts():
                holes = [h for h in part.holes if h.fastening != inp.id]
                snaps = [s for s in part.snaps if s.fastening != inp.id]
                if len(holes) < len(part.holes) or len(snaps) < len(part.snaps):
                    set_cuts(ctx, part.id, holes, snaps)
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
    material around the thread, support of the heads and room for the tool. For snap-fits: how far the
    hooks stretch, thickness, room to bend, and the wall around the slots. The final design gate needs it
    if there are any joints. Repeat it after any change to the parts, and, with snap-fits, of the print
    material. Strength isn't checked."""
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
        parameters={_KEY: _joints_hash(store, items)},
    )
    with recorded(ctx, run):
        shapes = {p: part_shape(store, p) for p in {i.part_id for i in assembly.instances}}
        solids = {i.id: placed(shapes[i.part_id], poses[i.id]) for i in assembly.instances}
        for n, f in enumerate(items):
            ctx.check_cancelled()
            ctx.progress(n / len(items), f"checking {f.id}")
            mine = {i: shapes[p] for i, p in _parts_of(assembly, f).items()}
            others = {i: s for i, s in solids.items() if not _is_hardware(f, i)}
            run.checks += _check(store, f, mine, poses, others, _parts_of(assembly, f))
            if f.method not in ("glue", "snap_fit") and sum(_is_hardware(f, i) for i in solids) < len(
                f.points
            ):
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
            *_snap_assumptions(store, items, assembly),
            *dict.fromkeys(text for f in items for text in _limits(store, f, _parts_of(assembly, f), poses)),
        ]
        if any(f.method == "screw_in_plastic" for f in items):
            run.assumptions.append(
                "Screws in plastic: a hole of 0.8 and a depth of 2 times the thread, as makers of such "
                "screws advise. That advice isn't specific to 3D prints."
            )
    return FastenCheckOut(run=run, failed=[f"{c.name}: {c.message}" for c in run.checks if not c.passed])


def _snap_assumptions(store: ProjectStore, items: list[Fastening], assembly: Assembly) -> list[str]:
    out = []
    for f in items:
        profile = _snap_profile(store, f, _parts_of(assembly, f)) if f.method == "snap_fit" else None
        if profile and profile.yield_strain:
            numbers = snap_numbers(profile)
            chosen = "" if store.load_print_plan().material else " No print material is chosen yet."
            out.append(
                f"Hooks of {f.id} in {numbers.name}: a printed test piece stays bent at "
                f"{numbers.yield_strain:g} % stretch ({numbers.source}). Other makers and settings "
                f"differ.{chosen} Formula and shares of that number: {FORMULA_SOURCE}."
            )
    return out


def _joints_hash(store: ProjectStore, items: list[Fastening]) -> str:
    """The checks of snap-fits also depend on the print material."""
    snaps = [f for f in items if f.method == "snap_fit"]
    if not snaps:  # as before joints could be snap-fits, so that older evidence stays valid
        return content_hash([f.model_dump(mode="json", exclude={"snap"}) for f in items])
    part_of = {i.id: i.part_id for i in store.load_assembly().instances}
    used = [_snap_profile(store, f, part_of) for f in snaps if f.instances[0] in part_of]
    return content_hash([items, used])


def check_joint_evidence(store: ProjectStore, proposal: Proposal, runs: list[SimRun]) -> list[str]:
    items = load_fastenings(store)
    now = (mechanical_design_hash(store), _joints_hash(store, items))
    if not items or any((r.design_hash, r.parameters.get(_KEY)) == now for r in runs):
        return []
    return ["the design has joints, so cite a passing fasten_check of the current design"]


register_evidence_validator(Gate.G4, check_joint_evidence)
