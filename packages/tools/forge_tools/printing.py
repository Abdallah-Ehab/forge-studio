"""3D printing: which printer and material the user has, what is printed or bought, and simple checks of each
part. All of it is an estimate from the geometry, not the result of a slicer."""

from collections import Counter
from collections.abc import Callable
from functools import lru_cache
from pathlib import Path
from typing import Literal

import numpy as np
from forge_core.errors import NotFound, ValidationFailed
from forge_core.schemas import (
    Id,
    MaterialProfile,
    Model,
    Part,
    PartPrinting,
    PrinterProfile,
    PrintPlan,
    Vec3,
)
from forge_core.store import ProjectStore
from forge_core.units import Mass, Quantity, QuantityVec3, q
from forge_mechanical.geometry import load_shape
from forge_mechanical.printability import (
    PrintMesh,
    Resting,
    Wall,
    print_mesh,
    resting_positions,
    suggest,
    thinnest_wall,
)
from forge_mechanical.stdlib import GENERATORS
from pydantic import Field

from forge_tools.print_profiles import (
    MATERIAL_NUMBERS,
    PRINTER_NUMBERS,
    PrintProfiles,
    all_profiles,
    edit_own,
    find_material,
    find_printer,
    is_preset,
)
from forge_tools.registry import ToolContext, tool

PRINTABLE = {"abs", "nylon", "petg", "pla"}  # anything else is bought or made in another way
NEVER_PRINTED = {"circuit_board"}
_BOUGHT = {"fastener", "motor"}
_WALL_TOLERANCE_MM = 0.05  # round surfaces are made of flat triangles, slightly inside the real shape
_SMALL_AREA_MM2 = 1.0
_SIDES = {
    (0, 0, 1): "top (+Z)", (0, 0, -1): "bottom (−Z)", (0, -1, 0): "front (−Y)", (0, 1, 0): "back (+Y)",
    (-1, 0, 0): "left (−X)", (1, 0, 0): "right (+X)",
}  # fmt: skip
NOTES = [
    "These are estimates from the shape of each part, not the result of a slicer. Look at the preview in "
    "your slicer before you print.",
    "The weight is for a solid part. Prints are usually hollow inside and need less, but supports are extra.",
    "Not checked: strength, warping, bridges, and whether the parts fit together after printing. A print is "
    "weakest where its layers join, so don't let the main load pull them apart.",
]


class NoArgs(Model):
    """No arguments."""


# --- What is printed ------------------------------------------------------------------------------


def is_printable(part: Part) -> bool:
    """A guess: made by the user in a plastic, rather than bought or cut from metal."""
    generator = GENERATORS.get(part.generator or "")
    bought = part.component_id is not None or (generator is not None and generator.category in _BOUGHT)
    return not bought and (part.material or "pla").lower() in PRINTABLE


def is_printed(plan: PrintPlan, part: Part) -> bool:
    """What was decided for the part, or else the guess."""
    choice = plan.parts.get(part.id)
    return choice.make == "print" if choice and choice.make else is_printable(part)


def current_parts(store: ProjectStore) -> list[Part]:
    """Every part, without wholes that are split, pieces that were put back together, and what combined parts
    are made of. Their files stay, but nobody has to print them."""
    parts = store.list_parts()
    used = {i.part_id for i in store.load_assembly().instances}

    def live(part: Part) -> bool:
        return part.id in used or any(live(p) for p in parts if p.piece and p.piece.of == part.id)

    split = {p.piece.of for p in parts if p.piece and live(p)}
    left = {p.id for p in parts if p.piece} | {f"{p.piece.of}-pin" for p in parts if p.piece}
    for part in parts:
        if made := part.combined:
            left |= {part.id, made.first, made.second}
    return [p for p in parts if p.id not in split and (p.id in used or p.id not in left)]


def quantities(store: ProjectStore, parts: list[Part]) -> Counter[Id]:
    """How often the assembly uses each part. Before anything is assembled, each part counts once."""
    counts = Counter(i.part_id for i in store.load_assembly().instances)
    return counts or Counter(p.id for p in parts)


# --- Profiles -------------------------------------------------------------------------------------


@tool(
    name="print_list_profiles",
    title="List printers and materials",
    read_only=True,
    destructive=False,
    requires_project=False,
    recorded=False,
)
def print_list_profiles(ctx: ToolContext, inp: NoArgs) -> PrintProfiles:
    """List the 3D printers and printing materials to choose from: presets, and the user's own. `sources` says
    where the numbers come from, and `unverified` which of them nobody confirmed. If the user's printer isn't
    there, add it with print_save_profile."""
    return all_profiles()


class SaveProfileIn(Model):
    printer: PrinterProfile | None = None
    material: MaterialProfile | None = None


@tool(
    name="print_save_profile",
    title="Save printer or material",
    read_only=False,
    destructive=True,
    requires_project=False,
)
def print_save_profile(ctx: ToolContext, inp: SaveProfileIn) -> PrintProfiles:
    """Add a printer or a material to the user's settings, for all projects, or replace one of their own with
    the same id. Take the numbers from the user or the maker, and give the page in `sources`. Without a source
    they are marked unverified. Presets can't be changed: save a copy under another id. Projects that use the
    profile keep their copy until it is chosen again with print_choose_profiles."""
    if (inp.printer is None) == (inp.material is None):
        raise ValidationFailed("give either a printer or a material")
    profile = inp.printer or inp.material
    assert profile is not None
    if is_preset(profile.id):
        raise ValidationFailed(f"{profile.id!r} is a preset, which can't be changed; use another id")
    numbers = PRINTER_NUMBERS if inp.printer else MATERIAL_NUMBERS
    profile.origin = "custom"
    if not profile.sources:
        if ctx.actor == "user":
            profile.sources = ["Entered by you"]
        else:
            profile.unverified = [n for n in numbers if getattr(profile, n) is not None]
    if isinstance(profile, MaterialProfile) and profile.yield_strain and not profile.yield_strain_source:
        profile.yield_strain_source = profile.sources[0] if profile.sources else ""
    with edit_own() as own:
        if inp.printer:
            own.printers = [p for p in own.printers if p.id != profile.id] + [inp.printer]
        elif inp.material:
            own.materials = [m for m in own.materials if m.id != profile.id] + [inp.material]
    return all_profiles()


class RemoveProfileIn(Model):
    kind: Literal["printer", "material"]
    id: Id


@tool(
    name="print_remove_profile",
    title="Remove printer or material",
    read_only=False,
    destructive=True,
    requires_project=False,
)
def print_remove_profile(ctx: ToolContext, inp: RemoveProfileIn) -> PrintProfiles:
    """Remove one of the user's own printers or materials from their settings. Projects that use it keep their
    copy. Presets can't be removed."""
    with edit_own() as own:
        profiles = own.printers if inp.kind == "printer" else own.materials
        if all(p.id != inp.id for p in profiles):
            raise NotFound(f"{inp.id!r} isn't one of the user's own {inp.kind} profiles")
        if inp.kind == "printer":
            own.printers = [p for p in own.printers if p.id != inp.id]
        else:
            own.materials = [m for m in own.materials if m.id != inp.id]
    return all_profiles()


# --- The project's choices ------------------------------------------------------------------------


class PlanOut(Model):
    plan: PrintPlan


class ChooseProfilesIn(Model):
    printer_id: Id | None = Field(default=None, description="From print_list_profiles; left out: unchanged")
    material_id: Id | None = Field(default=None, description="From print_list_profiles; left out: unchanged")


@tool(
    name="print_choose_profiles",
    title="Choose printer and material",
    read_only=False,
    destructive=True,
    any_stage=True,  # how a part is made isn't part of what the gates approve
)
def print_choose_profiles(ctx: ToolContext, inp: ChooseProfilesIn) -> PlanOut:
    """Record which printer and material this project uses. Nothing is assumed until this is done. Only choose
    what the user told you: if they didn't, ask with question_ask. The project keeps a copy of the numbers."""
    if inp.printer_id is None and inp.material_id is None:
        raise ValidationFailed("give a printer, a material or both")
    printer = find_printer(inp.printer_id) if inp.printer_id else None
    material = find_material(inp.material_id) if inp.material_id else None
    with ctx.project.edit_print_plan() as plan:
        plan.printer = printer or plan.printer
        plan.material = material or plan.material
        plan.chosen_by = ctx.actor
    ctx.emit("print.changed", plan)
    return PlanOut(plan=plan)


class SetPartIn(Model):
    part_id: Id
    make: Literal["print", "buy", "guess"] | None = Field(
        default=None, description="guess: let Forge decide by the part's material and origin"
    )
    material_id: Id | None = Field(default=None, description="Print this part in another material")
    use_project_material: bool = Field(default=False, description="Undo an earlier `material_id`")


@tool(
    name="print_set_part",
    title="Print or buy a part",
    read_only=False,
    destructive=True,
    any_stage=True,
)
def print_set_part(ctx: ToolContext, inp: SetPartIn) -> PlanOut:
    """Say whether a part is 3D printed or bought (or made in another way), or print it in a material of its
    own. It doesn't change the design. How many are needed follows from the assembly."""
    store = ctx.project
    part = store.load_part(inp.part_id)
    if inp.make == "print" and part.material in NEVER_PRINTED:
        raise ValidationFailed(f"{part.name} is a circuit board, which can't be 3D printed")
    if inp.make is None and inp.material_id is None and not inp.use_project_material:
        raise ValidationFailed("give something to change")
    if inp.material_id and inp.use_project_material:
        raise ValidationFailed("give either material_id or use_project_material")
    material = find_material(inp.material_id) if inp.material_id else None
    with store.edit_print_plan() as plan:
        choice = plan.parts.setdefault(inp.part_id, PartPrinting())
        if inp.make is not None:
            choice.make = None if inp.make == "guess" else inp.make
        if material or inp.use_project_material:
            choice.material = material
        if choice == PartPrinting():
            del plan.parts[inp.part_id]
    ctx.emit("print.changed", plan)
    return PlanOut(plan=plan)


# --- Checks ---------------------------------------------------------------------------------------


class PrintCheck(Model):
    id: Literal["bed", "wall", "overhang", "mesh", "material"]
    status: Literal["ok", "warning", "problem", "not_checked"]
    text: str


class PrintOrientation(Model):
    down: Vec3 = Field(description="Direction in the part's own axes that points to the bed")
    as_drawn: bool
    text: str = Field(description="What to do")
    reason: str
    turn: Quantity = Field(description="Extra turn around the vertical axis, needed to fit the bed")
    height: Quantity
    contact_area: Quantity
    support_area: Quantity = Field(description="Surface that is too flat to print without support")


class PartPrint(Model):
    part_id: Id
    name: str
    piece_of: str | None = Field(description="Name of the whole part, if this is a piece of it")
    make: Literal["print", "buy"]
    guessed: bool = Field(description="True if nobody decided this yet")
    quantity: int = Field(description="How many the assembly needs")
    size: QuantityVec3 | None = Field(description="Along x, y and z, as drawn")
    material: MaterialProfile | None = Field(description="What it's printed in, if chosen")
    own_material: bool = Field(description="The part has a material of its own")
    weight: Mass | None = Field(description="Of one solid piece, at most what it needs without supports")
    orientation: PrintOrientation | None
    checks: list[PrintCheck] = Field(description="Empty for a part that isn't printed")


class PrintCheckIn(Model):
    part_ids: list[Id] | None = Field(default=None, description="Default: every part")


class PrintCheckOut(Model):
    plan: PrintPlan
    outdated: list[Id] = Field(
        description="Profiles that have changed in the user's settings since this project copied them"
    )
    parts: list[PartPrint]
    notes: list[str]


@lru_cache(maxsize=32)
def _mesh(path: Path, changed: int, size: int) -> PrintMesh:
    return print_mesh(load_shape(path))


@lru_cache(maxsize=64)
def _wall(path: Path, changed: int, size: int) -> Wall | None:
    return thinnest_wall(_mesh(path, changed, size))


def measured_mesh(store: ProjectStore, part: Part) -> PrintMesh | None:
    """The part's surface as it is exported, or None if it was never built."""
    path = store.resolve("mechanical", "exports", f"{part.id}.brep")
    if not path.exists():
        return None
    info = path.stat()
    return _mesh(path, info.st_mtime_ns, info.st_size)


def _area(value: float) -> str:
    return f"{value:.0f} mm²" if value < 1000 else f"{value / 100:.0f} cm²"


def _mm(values: object) -> str:
    return " × ".join(f"{v:.4g}" for v in np.atleast_1d(np.asarray(values, dtype=float))) + " mm"


def side_name(down: np.ndarray) -> str:
    x, y, z = (float(v) for v in down)
    known = _SIDES.get((round(x), round(y), round(z))) if max(abs(x), abs(y), abs(z)) > 0.9999 else None
    return known or f"flat side that faces ({x:.2f}, {y:.2f}, {z:.2f})"


def _orientation(best: Resting, drawn: Resting) -> PrintOrientation:
    same = best is drawn
    text = "Print it as it is drawn." if same else f"Lay it on its {side_name(best.down)}."
    if best.fits and best.turn:
        text += f" Turn it {best.turn}° on the bed, or it doesn't fit."
    reasons = []
    if not same and drawn.fits is False and best.fits:
        reasons.append("As drawn, it doesn't fit the printer.")
    if best.overhang < _SMALL_AREA_MM2:
        reasons.append("Nothing needs support.")
    else:
        reasons.append(f"About {_area(best.overhang)} needs support.")
    if not same and drawn.overhang > best.overhang + _SMALL_AREA_MM2:
        reasons.append(f"As drawn, it would be {_area(drawn.overhang)}.")
    if best.contact < _SMALL_AREA_MM2:
        reasons.append("No flat side touches the bed, so it needs a raft or a brim.")
    else:
        reasons.append(f"It stands on {_area(best.contact)} of flat surface.")
        if best.height > 5 * best.contact**0.5:
            reasons.append("That is little for its height, so add a brim.")
    return PrintOrientation(
        down=[round(float(v), 4) + 0.0 for v in best.down],
        as_drawn=same,
        text=text,
        reason=" ".join(reasons),
        turn=q(best.turn, "deg"),
        height=q(round(best.height, 2), "mm"),
        contact_area=q(round(best.contact, 1), "mm^2"),
        support_area=q(round(best.overhang, 1), "mm^2"),
    )


def _bed_check(printer: PrinterProfile | None, mesh: PrintMesh, positions: list[Resting]) -> PrintCheck:
    if printer is None:
        return PrintCheck(id="bed", status="not_checked", text="Choose a printer to see whether it fits.")
    space = _mm([v.m_as("mm") for v in (printer.bed_x, printer.bed_y, printer.height)])
    if any(p.fits for p in positions):
        return PrintCheck(id="bed", status="ok", text=f"Fits the {printer.name} ({space}).")
    return PrintCheck(
        id="bed",
        status="problem",
        text=f"Too large for the {printer.name}: the part is {_mm(np.round(mesh.size, 1))} and there is "
        f"room for {space}. None of the {len(positions)} positions that were tried fits. Split the part, "
        "change the design, or use a larger printer.",
    )


def _wall_check(
    printer: PrinterProfile | None, material: MaterialProfile | None, wall: Wall | None
) -> PrintCheck:
    if wall is None:
        text = "Found no two sides that face each other, so there was no wall to measure."
        return PrintCheck(id="wall", status="not_checked", text=text)
    x, y, z = np.round(wall.position, 1) + 0.0
    found = f"The thinnest wall is about {wall.thickness:.2f} mm, near x {x:g}, y {y:g}, z {z:g} mm."
    if material is None:
        return PrintCheck(id="wall", status="not_checked", text=f"{found} Choose a material to judge it.")
    least = material.min_wall.m_as("mm")
    if wall.thickness >= least - _WALL_TOLERANCE_MM:
        text = f"{found} {material.name} needs {least:g} mm."
        return PrintCheck(id="wall", status="ok", text=text)
    text = f"Too thin. {found} {material.name} needs at least {least:g} mm."
    if printer and wall.thickness < printer.nozzle.m_as("mm"):
        text += (
            f" It's narrower than the {printer.nozzle.m_as('mm'):g} mm nozzle, so it may not print at all."
        )
    return PrintCheck(id="wall", status="problem", text=text)


def _check_part(
    path: Path, part: Part, printer: PrinterProfile | None, material: MaterialProfile | None, walls: bool
) -> tuple[list[PrintCheck], PrintOrientation | None, Quantity | None]:
    info = path.stat()
    mesh = _mesh(path, info.st_mtime_ns, info.st_size)
    closed = mesh.open_edges == 0
    room = (printer.bed_x, printer.bed_y, printer.height) if printer else None
    bed = (room[0].m_as("mm"), room[1].m_as("mm"), room[2].m_as("mm")) if room else None
    steepest = material.max_overhang.m_as("deg") if material else 90
    positions = resting_positions(mesh, steepest, bed)
    best = suggest(mesh, positions)
    checks = [_bed_check(printer, mesh, positions)]
    if walls:
        wall = _wall(path, info.st_mtime_ns, info.st_size)
        checks.append(_wall_check(printer, material, wall))
    if material is None:
        text = "Choose a material to see what needs support."
        checks.append(PrintCheck(id="overhang", status="not_checked", text=text))
    elif best.overhang < _SMALL_AREA_MM2:
        text = f"Nothing is steeper than {steepest:g}° in the suggested position."
        checks.append(PrintCheck(id="overhang", status="ok", text=text))
    else:
        text = (
            f"About {_area(best.overhang)} is steeper than {steepest:g}° in the suggested position and needs "
            "support. Small holes and short bridges often print without."
        )
        checks.append(PrintCheck(id="overhang", status="warning", text=text))
    checks.append(
        PrintCheck(id="mesh", status="ok", text="The surface is closed.")
        if closed
        else PrintCheck(
            id="mesh",
            status="problem",
            text=f"The surface has gaps ({mesh.open_edges} loose edges), so a slicer may fill it wrongly. "
            "The part has to be rebuilt as one closed solid.",
        )
    )
    designed = (part.material or "").lower()
    if material and designed and designed != material.material.lower():
        text = f"Designed in {designed}, so its weight and strength will differ in {material.name}."
        checks.append(PrintCheck(id="material", status="warning", text=text))
    weight = q(round(mesh.volume * material.density.m_as("g/mm^3"), 2), "g") if material and closed else None
    return checks, _orientation(best, positions[0]) if material else None, weight


def suggested_down(store: ProjectStore, part: Part, material: MaterialProfile | None) -> np.ndarray:
    """The side of the part that lies on the bed in the suggested position, in the part's coordinates."""
    printer = store.load_print_plan().printer
    bed = (printer.bed_x.m_as("mm"), printer.bed_y.m_as("mm"), printer.height.m_as("mm")) if printer else None
    mesh = print_mesh(load_shape(store.resolve("mechanical", "exports", f"{part.id}.brep")))
    steepest = material.max_overhang.m_as("deg") if material else 45
    return suggest(mesh, resting_positions(mesh, steepest, bed)).down


def _outdated(plan: PrintPlan) -> list[Id]:
    profiles = all_profiles()
    now: dict[tuple[str, str], PrinterProfile | MaterialProfile] = {
        **{("printer", p.id): p for p in profiles.printers},
        **{("material", m.id): m for m in profiles.materials},
    }
    used: list[tuple[str, PrinterProfile | MaterialProfile | None]] = [
        ("printer", plan.printer),
        ("material", plan.material),
    ]
    used += [("material", c.material) for c in plan.parts.values()]
    changed = [p.id for kind, p in used if p and (kind, p.id) in now and now[kind, p.id] != p]
    return list(dict.fromkeys(changed))


def check_prints(
    store: ProjectStore,
    part_ids: list[Id] | None = None,
    step: Callable[[float, str], None] | None = None,
    walls: bool = True,
) -> PrintCheckOut:
    """`walls=False` leaves out the thinnest wall, which takes the most time."""
    plan = store.load_print_plan()
    every = current_parts(store)
    counts = quantities(store, every)
    if part_ids is not None and (missing := sorted(set(part_ids) - {p.id for p in every})):
        raise NotFound(f"no part {missing[0]!r}", {"known": [p.id for p in every]})
    parts = [p for p in every if part_ids is None or p.id in part_ids]
    out = []
    for n, part in enumerate(parts):
        if step:
            step(n / len(parts), f"checking {part.name}")
        choice = plan.parts.get(part.id) or PartPrinting()
        printed = is_printed(plan, part)
        material = (choice.material or plan.material) if printed else None
        checks, orientation, weight = [], None, None
        path = store.resolve("mechanical", "exports", f"{part.id}.brep")
        if printed and path.exists():
            checks, orientation, weight = _check_part(path, part, plan.printer, material, walls)
        elif printed:
            text = "The part has no geometry. It has to be built again."
            checks = [PrintCheck(id="mesh", status="not_checked", text=text)]
        box = part.bounding_box
        size = np.array(box.max.m_as("mm")) - np.array(box.min.m_as("mm")) if box else ()
        out.append(
            PartPrint(
                part_id=part.id,
                name=part.name,
                piece_of=store.load_part(part.piece.of).name if part.piece else None,
                make="print" if printed else "buy",
                guessed=choice.make is None,
                quantity=counts[part.id],
                size=QuantityVec3(value=[round(float(v), 2) for v in size], unit="mm") if box else None,
                material=material,
                own_material=choice.material is not None,
                weight=weight,
                orientation=orientation,
                checks=checks,
            )
        )
    return PrintCheckOut(plan=plan, outdated=_outdated(plan), parts=out, notes=NOTES)


@tool(
    name="print_check_parts",
    title="Check parts for printing",
    read_only=True,
    destructive=False,
    long_running=True,
    recorded=False,  # the page calls it whenever something changes
)
def print_check_parts(ctx: ToolContext, inp: PrintCheckIn) -> PrintCheckOut:
    """Check the printed parts against the project's printer and material: does each fit the bed in some
    position, its thinnest wall, what needs support, whether its surface is closed, and which way to lay it,
    with the reason. Also says for every part whether it's printed or bought, how many are needed, and its
    weight. These are estimates, not a slicer result: say so. What needs a printer or material that isn't
    chosen yet is `not_checked`. For a part that is too large, ask the user what to do with question_ask:
    split it with print_split_part, change the design, or use a larger printer. print_arrange_beds makes
    files for the slicer."""

    def step(fraction: float, message: str) -> None:
        ctx.check_cancelled()
        ctx.progress(fraction, message, record=False)

    return check_prints(ctx.project, inp.part_ids, step)
