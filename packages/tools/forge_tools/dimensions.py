"""Changing the dimensions of a part by hand."""

from typing import Annotated

from forge_core.errors import GateLocked, SandboxViolation, ValidationFailed
from forge_core.schemas import Gate, Id, Model, Params, Part, Stage
from forge_core.store import ProjectStore
from forge_core.workflow import SEGMENTS, check_window, segment_index
from forge_mechanical.dimensions import Dimension, checked, generator_dimensions, script_dimensions
from forge_mechanical.imported import SCRIPTS, file_kind
from forge_mechanical.stdlib import GENERATORS
from pydantic import Field

from forge_tools.mechanical import UpdatePartIn, cad_update_part, whole_of
from forge_tools.registry import ToolContext, tool

_GATE_NAMES = {Gate.G1: "Concept", Gate.G2: "Circuit", Gate.G3: "Mechanism", Gate.G4: "Final design"}
"""As the user sees them."""


class Lock(Model):
    reason: str
    reopen: Gate | None = Field(description="Reopening this gate unlocks the parts. Only the user can do it")


def parts_lock(store: ProjectStore) -> Lock | None:
    """Why 3D parts can't change now, in words for the user, or None if they can."""
    try:
        check_window(store, Stage.MECH_DESIGN)
        return None
    except GateLocked as exc:
        details = exc.details
    if "proposal_id" in details:
        return Lock(
            reason="An approval is waiting for your answer. Approve it or request changes first.", reopen=None
        )
    if "gates" in details:
        return Lock(
            reason="An earlier approval of this project is missing or not valid, so its parts are locked.",
            reopen=None,
        )
    gate = Gate(details["gate"])
    if gate is SEGMENTS[segment_index(Stage.MECH_DESIGN)][1]:
        return Lock(
            reason=f"{_GATE_NAMES[gate]} is approved, so the parts are locked. To change one, reopen "
            f"{_GATE_NAMES[gate]}. You then approve it again when the change is checked.",
            reopen=gate,
        )
    if gate in store.load_project().approved_gates:
        return Lock(
            reason="This project was approved without 3D parts. To work on them, reopen "
            f"{_GATE_NAMES[gate]} and ask your agent to add them.",
            reopen=gate,
        )
    return Lock(reason=f"Parts can be changed after {_GATE_NAMES[gate]} is approved.", reopen=None)


def _used(store: ProjectStore, part_id: Id) -> int:
    """In how many places its shape is, also inside of combined parts."""
    count = sum(i.part_id == part_id for i in store.load_assembly().instances)
    made = [p for p in store.list_parts() if p.combined and part_id in (p.combined.first, p.combined.second)]
    return count + sum(_used(store, p.id) for p in made)


class DimensionsIn(Model):
    part_id: Id


class DimensionsOut(Model):
    part_id: Id
    name: str
    fixed: str | None = Field(description="Why this part's dimensions can never be changed here, if so")
    locked: Lock | None = Field(description="Why no part can be changed right now, if so")
    dimensions: list[Dimension]
    notes: list[str]
    used: int = Field(description="How many times the part is in the assembly")


def _read(store: ProjectStore, part: Part) -> tuple[list[Dimension], str | None, list[str]]:
    """The dimensions, why they are fixed, and notes."""
    if part.generator in GENERATORS:
        found, unknown = generator_dimensions(part.generator, part.parameters), []
    elif part.combined:
        first, second = (store.load_part(p) for p in (part.combined.first, part.combined.second))
        why = f"It's made of {first.name} ({first.id}) and {second.name} ({second.id}), so change those."
        return [], why, []
    elif part.file:
        found, unknown = script_dimensions(SCRIPTS[file_kind(part.file)], part.parameters)
    elif part.script_path and (path := store.resolve(part.script_path)).exists():
        found, unknown = script_dimensions(path.read_text(), part.parameters)
    else:
        return [], "Forge can't find how this part was made, so it can't make it again with other sizes.", []
    if part.component_id:
        return found, (
            f"This is a bought part ({part.component_id}), so its size is set by its maker. "
            "To use another size, ask your agent for another part."
        ), []  # fmt: skip
    notes = []
    if unknown:
        notes.append(f"Not shown, because the script calculates it: {', '.join(unknown)}.")
    if not found:
        return [], (
            "The script that makes this part has no named dimensions, so there is nothing to change here. "
            "Ask your agent to make its sizes adjustable."
        ), notes  # fmt: skip
    if part.generator and GENERATORS[part.generator].category in ("fastener", "motor"):
        notes.append("You buy this part, so use sizes that are sold.")
    if part.script_path and any(d.kind == "number" for d in found):
        notes.append("Values without a unit: lengths are in mm and angles in degrees.")
    return found, None, notes


@tool(
    name="cad_get_dimensions",
    title="Get dimensions",
    read_only=True,
    destructive=False,
    recorded=False,
)
def cad_get_dimensions(ctx: ToolContext, inp: DimensionsIn) -> DimensionsOut:
    """Return a part's named dimensions with their units and known limits, and in plain words why they can't
    be changed. For a piece of a split part, these are the dimensions of the whole. Bought parts and scripts
    without parameters are fixed, and a gate can lock all parts."""
    store = ctx.project
    asked = store.load_part(inp.part_id)
    part = whole_of(store, asked)
    found, fixed, notes = _read(store, part)
    if asked.piece:
        notes.insert(0, f"These are the sizes of the whole {part.name}. All its pieces are made again.")
    return DimensionsOut(
        part_id=part.id,
        name=part.name,
        fixed=fixed,
        locked=parts_lock(store),
        dimensions=found,
        notes=notes,
        used=_used(store, asked.id),
    )


class SetDimensionsIn(Model):
    part_id: Id
    values: Annotated[Params, Field(min_length=1)] = Field(
        description="New values by name. The others stay as they are"
    )


@tool(
    name="cad_set_dimensions",
    title="Change dimensions",
    read_only=False,
    destructive=True,
    stage=Stage.MECH_DESIGN,
    long_running=True,
)
def cad_set_dimensions(ctx: ToolContext, inp: SetDimensionsIn) -> DimensionsOut:
    """Change named dimensions of a part, within the limits from cad_get_dimensions, and rebuild it. Every
    instance changes, other parts don't move, and earlier checks and simulations no longer count. If the part
    can't be built with the new values, it stays as it was."""
    store = ctx.project
    part = whole_of(store, store.load_part(inp.part_id))
    found, fixed, _ = _read(store, part)
    if fixed:
        raise ValidationFailed(fixed)
    known = {d.name: d for d in found}
    if unknown := sorted(set(inp.values) - set(known)):
        raise ValidationFailed(f"{part.name} has no dimension {', '.join(unknown)}", {"known": sorted(known)})
    new = {name: checked(known[name], value) for name, value in inp.values.items()}
    if new := {name: value for name, value in new.items() if value != known[name].value}:
        try:
            cad_update_part(ctx, UpdatePartIn(part_id=part.id, parameters=new))
        except (ValidationFailed, SandboxViolation) as exc:
            why = exc.message.removeprefix(f"{part.generator}: ")
            text = f"{part.name} can't be made with these values, so it stays as it was. Reason: {why}"
            raise type(exc)(text, exc.details) from exc
    return cad_get_dimensions(ctx, DimensionsIn(part_id=inp.part_id))
