"""Cases for circuits: build one around measured boards, and prove that everything fits and can be reached."""

import json
import uuid

from forge_core.errors import NotFound, ValidationFailed
from forge_core.files import write_text_atomic
from forge_core.schemas import (
    Gate,
    Model,
    PartInstance,
    Proposal,
    SimKind,
    SimRun,
    Stage,
    Transform,
    content_hash,
)
from forge_core.store import ProjectStore
from forge_core.units import QuantityVec3
from forge_core.workflow import approved_kind, register_evidence_validator
from forge_mechanical.assembly import pose
from forge_mechanical.enclosure import BASE, LID, CaseContents, CaseStyle, check_case, plan_case
from forge_mechanical.geometry import placed
from forge_parts import get_part
from pydantic import Field

from forge_tools.fastenings import (
    FastenRemoveIn,
    fasten_parts,
    fasten_remove,
    load_fastenings,
    print_material,
    snap_numbers,
)
from forge_tools.mechanical import (
    CreatePartIn,
    UpdatePartIn,
    cad_create_part,
    cad_update_part,
    mechanical_design_hash,
    part_shape,
)
from forge_tools.registry import ToolContext, tool
from forge_tools.runs import recorded

CONTENTS_FILE = ("mechanical", "case.json")
_CONTENTS_KEY = "case_contents"


def load_contents(store: ProjectStore) -> CaseContents | None:
    path = store.resolve(*CONTENTS_FILE)
    return CaseContents.model_validate(json.loads(path.read_text())) if path.exists() else None


def _by_hand(component_id: str) -> str | None:
    """What the user does with this component, if they have to reach or see it."""
    part = get_part(component_id)
    if part.category in ("connector", "switch"):
        return part.category
    if "potentiometer" in component_id:
        return "knob"
    return "LED" if "LED" in part.name.split() else None


def listing_problems(store: ProjectStore, contents: CaseContents) -> tuple[list[str], list[str]]:
    """(problems, remarks for the user) about components of the circuit that the case leaves out."""
    circuit = {c.ref: c.component_id for c in store.load_circuit().components}
    items = {ref: i for b in contents.boards for i in b.items for ref in i.refs}
    boards = {ref for b in contents.boards for ref in b.refs}
    problems, remarks, silent = [], [], []
    if unknown := sorted((items.keys() | boards | contents.outside.keys()) - circuit.keys()):
        problems.append(f"not in the circuit: {', '.join(unknown)}")
    for ref, component_id in circuit.items():
        use = _by_hand(component_id)
        if reason := contents.outside.get(ref):
            remarks.append(f"{ref} is outside the case: {reason}")
        elif ref in items:
            if use and items[ref].opening == "inside":
                if not items[ref].reason.strip():
                    problems.append(f"{ref} is a {use}, so give it an opening, or a reason to keep it inside")
                else:
                    remarks.append(f"{ref} ({use}) stays inside: {items[ref].reason}")
        elif ref not in boards:
            if use:
                problems.append(f"{ref} is a {use}, but no item in the case has it in its refs")
            else:
                silent.append(ref)
    if silent:
        remarks.append(
            f"Not placed one by one: {', '.join(silent)}. They must be lower than the parts listed."
        )
    return problems, remarks


class CaseCreateIn(Model):
    contents: CaseContents
    style: CaseStyle = Field(default_factory=CaseStyle)
    material: str = Field(default="pla", description="Of the case and lid; the user's choice")


class CaseCreateOut(Model):
    parts: list[str]
    outside_size: QuantityVec3
    notes: list[str]


@tool(
    name="case_create",
    title="Create case",
    read_only=False,
    destructive=True,
    stage=Stage.MECH_DESIGN,
    long_running=True,
)
def case_create(ctx: ToolContext, inp: CaseCreateIn) -> CaseCreateOut:
    """Build a printed box with a flat lid around the given boards, and place everything in the assembly:
    standoffs under the mounting holes, and an opening for every item that isn't `inside`. The user chooses
    in `style.closing` how the lid is held: `screws`, or `snaps`, which adds hooks to the lid and slots to
    the walls as a joint made with fasten_parts, so check it with fasten_check too. Calling it again
    replaces the case and its boards. Take dimensions from a drawing that you have read, or ask the user to
    measure them; never guess. Every connector, switch, knob and LED of the circuit has to be in an item's
    refs, or in `outside`. It doesn't prove that the case fits: case_check does."""
    store = ctx.project
    problems, remarks = listing_problems(store, inp.contents)
    if problems:
        raise ValidationFailed("the contents don't match the circuit", {"problems": problems})
    printed_in = print_material(store.load_print_plan(), LID, inp.material)
    plan = plan_case(
        inp.contents,
        inp.style,
        snap_numbers(printed_in) if printed_in else None,
        printed_in.clearance.m_as("mm") if printed_in else 0.5,
    )
    before = load_contents(store)
    names = {b.id: b.id.replace("-", " ").capitalize() for b in inp.contents.boards} | {
        BASE: "Case",
        LID: "Lid",
    }
    known = {p.id for p in store.list_parts()}
    ours = {b.id for b in before.boards} if before else set()
    if clash := sorted((plan.scripts.keys() & known) - ours - {BASE, LID}):
        raise ValidationFailed(f"parts with these ids exist already; use other board ids: {', '.join(clash)}")
    # Joints of the old case don't fit the new one.
    undone = [f.id for f in load_fastenings(store) if set(f.instances) & (ours | {BASE, LID})]
    for joint in undone:
        fasten_remove(ctx, FastenRemoveIn(id=joint))
    for n, (part_id, script) in enumerate(plan.scripts.items()):
        ctx.check_cancelled()
        ctx.progress(n / len(plan.scripts), f"building {names[part_id]}")
        material = inp.material if part_id in (BASE, LID) else "circuit_board"
        if part_id in known:
            # The new script has its own defaults, so the old parameters must not carry over.
            store.load_part(part_id)
            with_defaults = UpdatePartIn(
                part_id=part_id, name=names[part_id], script=script, material=material
            )
            _forget_parameters(store, part_id)
            cad_update_part(ctx, with_defaults)
        else:
            cad_create_part(
                ctx, CreatePartIn(part_id=part_id, name=names[part_id], script=script, material=material)
            )
    with store.edit_assembly() as assembly:
        gone = ours | plan.scripts.keys()
        kept = [i for i in assembly.instances if i.id not in gone]
        assembly.instances = [
            PartInstance(
                id=i, part_id=i, transform=Transform(translation=QuantityVec3.of(at[0], at[1], at[2], "mm"))
            )
            for i, at in plan.positions.items()
        ] + kept
        left = {i.id for i in assembly.instances}
        assembly.joints = [j for j in assembly.joints if {x for x in (j.parent, j.child) if x} <= left]
    ctx.emit("assembly.changed", store.load_assembly())
    write_text_atomic(store.artifact_path(*CONTENTS_FILE), inp.contents.model_dump_json(indent=2) + "\n")
    if plan.lid_joint:
        try:
            joined = fasten_parts(ctx, plan.lid_joint)
        except ValidationFailed as exc:
            problems = exc.details.get("problems") or [exc.message]
            raise ValidationFailed(
                "the case is built, but its lid can't get hooks; change the contents or the style and call "
                "case_create again, or close the lid with screws",
                {"problems": problems},
            ) from exc
        held = (
            f"The lid is held by {len(plan.lid_joint.points)} hooks. To open it, press the noses in through "
        )
        remarks += [held + "the slots in the walls.", *(f"Not checked: {t}" for t in joined.not_checked)]
    x, y, z = plan.outside_size
    if undone:
        remarks.append(f"The joints {', '.join(undone)} were removed with the old case; make them again.")
    notes = [*remarks, "The mass of the boards is a rough guess, as if every part on them were solid board."]
    return CaseCreateOut(parts=list(plan.scripts), outside_size=QuantityVec3.of(x, y, z, "mm"), notes=notes)


def _forget_parameters(store: ProjectStore, part_id: str) -> None:
    part = store.load_part(part_id)
    part.parameters = {}
    store.save_part(part)


class CaseCheckIn(Model):
    title: str = "Everything fits in the case"


class CaseCheckOut(Model):
    run: SimRun
    failed: list[str]


@tool(
    name="case_check",
    title="Check case",
    read_only=True,
    destructive=False,
    stage=Stage.MECH_SIM,
    long_running=True,
)
def case_check(ctx: ToolContext, inp: CaseCheckIn) -> CaseCheckOut:
    """Check the case as it is in the assembly now, also after you changed it: room around every board and
    item, support and screw holes under the boards, a free way to every connector, switch, knob and LED, and a
    lid that closes. The result is evidence for the final design gate. Heat, strength, water and dust are not
    checked."""
    store = ctx.project
    contents = load_contents(store)
    if contents is None:
        raise ValidationFailed("there is no case yet; make one with case_create")
    assembly = store.load_assembly()
    part_of = {i.id: i.part_id for i in assembly.instances}
    if missing := sorted({BASE, LID, *(b.id for b in contents.boards)} - part_of.keys()):
        raise NotFound(f"not in the assembly: {', '.join(missing)}")
    problems, remarks = listing_problems(store, contents)
    if problems:
        raise ValidationFailed("the contents don't match the circuit", {"problems": problems})
    design_hash = mechanical_design_hash(store)
    run = SimRun(
        id=f"case-{uuid.uuid4().hex[:10]}",
        kind=SimKind.GEOMETRY,
        title=inp.title,
        inputs_hash=content_hash([design_hash, contents]),
        design_hash=design_hash,
        status="running",
        parameters={_CONTENTS_KEY: content_hash(contents)},
    )
    with recorded(ctx, run):
        poses = pose(assembly)
        solids = {i: placed(part_shape(store, part_of[i]), poses[i]) for i in (BASE, LID)}
        run.checks = check_case(contents, solids, poses)
        run.assumptions = [
            *(f"Dimensions of {b.id}: {b.source}." for b in contents.boards),
            *(f"{b.id} is held by {b.held_by}." for b in contents.boards if b.held_by),
            *remarks,
            "Not checked: heat, strength, water, dust, and room for cables inside.",
            *(
                f"The hooks of {f.id} are checked by fasten_check, not here."
                for f in load_fastenings(store)
                if f.method == "snap_fit" and LID in f.instances
            ),
        ]
    return CaseCheckOut(run=run, failed=[f"{c.name}: {c.message}" for c in run.checks if not c.passed])


def check_case_evidence(store: ProjectStore, proposal: Proposal, runs: list[SimRun]) -> list[str]:
    """A project of a circuit in a case needs a passing check of the case as it is now."""
    if approved_kind(store) != "case":
        return []
    contents = load_contents(store)
    if contents is None:
        return ["there is no case yet; make one with case_create"]
    now = (mechanical_design_hash(store), content_hash(contents))
    if not any((r.design_hash, r.parameters.get(_CONTENTS_KEY)) == now for r in runs):
        return ["cite a passing case_check of the current design"]
    return listing_problems(store, contents)[0]


register_evidence_validator(Gate.G4, check_case_evidence)
