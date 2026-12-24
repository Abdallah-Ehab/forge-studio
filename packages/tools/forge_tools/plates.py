"""Laying the printed parts out on the bed, one file per bed. It needs no AI: the Print tab has a button."""

from itertools import groupby

from forge_core.errors import NotFound, ValidationFailed
from forge_core.files import write_bytes_atomic
from forge_core.schemas import Id, MaterialProfile, Model, RelPath
from forge_core.units import Length, Quantity, q
from forge_mechanical.plates import arrange, silhouette, write_3mf
from forge_mechanical.printability import resting_positions, suggest
from pydantic import Field, field_validator

from forge_tools.printing import current_parts, is_printed, measured_mesh, quantities
from forge_tools.registry import ToolContext, tool

MAX_COPIES = 100
MAX_BEDS = 12
GAP_MM = 5.0
NOTES = [
    "Open a file as a project in your slicer (3MF). Some slicers ask whether to load only the shapes, or "
    "place the parts again themselves. Both are fine.",
    "The file has no print settings. Choose the printer, the material and supports in your slicer.",
    "The places leave room between the parts, but not for a wide brim. Ask for a larger gap if you use one.",
]


class ArrangeIn(Model):
    part_ids: list[Id] | None = Field(
        default=None,
        min_length=1,
        description="Default: every printed part, as often as the assembly needs it",
    )
    gap: Length | None = Field(default=None, description="Room between two parts, 1 to 50 mm. Default: 5 mm")

    @field_validator("gap")
    @classmethod
    def _sensible(cls, value: Quantity | None) -> Quantity | None:
        if value is not None and not 1 <= value.m_as("mm") <= 50:
            raise ValueError("the gap must be between 1 and 50 mm")
        return value


class BedPart(Model):
    part_id: Id
    name: str
    outline: list[tuple[float, float]] = Field(
        description="Seen from above, in mm from the front left corner of the bed"
    )
    height: Length


class BedOut(Model):
    path: RelPath = Field(description="The 3MF file")
    material: str
    parts: list[BedPart]


class ArrangeOut(Model):
    bed_x: Length
    bed_y: Length
    beds: list[BedOut] = Field(description="Each is one print, in one material")
    left_out: list[str] = Field(description="Parts that are on no bed, and why")
    notes: list[str]


@tool(
    name="print_arrange_beds",
    title="Arrange parts on the bed",
    read_only=True,
    destructive=False,
    long_running=True,
)
def print_arrange_beds(ctx: ToolContext, inp: ArrangeIn) -> ArrangeOut:
    """Lay the printed parts out on the bed of the project's printer, each in the suggested position and as
    often as the assembly needs it, and write one 3MF file per bed for the user's slicer. Parts in different
    materials get different beds. Needs the printer and the material to be chosen. A part that is too large is
    left out: see print_plan_split. The user can do the same in the Print tab."""
    store = ctx.project
    plan = store.load_print_plan()
    if plan.printer is None:
        raise ValidationFailed("choose a printer first")
    every = current_parts(store)
    if inp.part_ids and (unknown := sorted(set(inp.part_ids) - {p.id for p in every})):
        raise NotFound(f"no part {unknown[0]!r}", {"known": [p.id for p in every]})
    size = [side.m_as("mm") for side in (plan.printer.bed_x, plan.printer.bed_y, plan.printer.height)]
    bed = (size[0], size[1], size[2])
    counts = quantities(store, every)
    left_out: list[str] = []
    ready = []
    chosen = [p for p in every if is_printed(plan, p) and (not inp.part_ids or p.id in inp.part_ids)]
    if inp.part_ids:
        left_out += [f"{p.name}: it's bought" for p in every if p.id in inp.part_ids and p not in chosen]
    for n, part in enumerate(chosen):
        ctx.check_cancelled()
        ctx.progress(0.5 * n / len(chosen), f"turning {part.name}", record=False)
        own = plan.parts.get(part.id)
        material = (own and own.material) or plan.material
        if material is None:
            raise ValidationFailed("choose a material first")
        mesh = measured_mesh(store, part)
        if mesh is None:
            left_out.append(f"{part.name}: it has no geometry and has to be built again")
            continue
        best = suggest(mesh, resting_positions(mesh, material.max_overhang.m_as("deg"), bed))
        if not best.fits:
            left_out.append(f"{part.name}: too large for the {plan.printer.name}")
            continue
        ready.append((material, part, mesh, best, max(1, counts[part.id])))
    if (total := sum(r[4] for r in ready)) > MAX_COPIES:
        raise ValidationFailed(f"that is {total} pieces; choose some parts, for {MAX_COPIES} pieces at most")

    def by(row: tuple[MaterialProfile, *tuple[object, ...]]) -> str:
        return row[0].id

    gap = inp.gap.m_as("mm") if inp.gap else GAP_MM
    beds: list[BedOut] = []
    groups = [list(rows) for _, rows in groupby(sorted(ready, key=by), key=by)]
    for n, rows in enumerate(groups):
        ctx.check_cancelled()
        ctx.progress(0.5 + 0.5 * n / len(groups), f"arranging {rows[0][0].name}", record=False)
        pieces = [(part, mesh, best) for _, part, mesh, best, count in rows for _ in range(count)]
        found, late = arrange([(m, b) for _, m, b in pieces], (bed[0], bed[1]), gap, MAX_BEDS)
        left_out += [f"{pieces[i][0].name}: {MAX_BEDS} beds are full" for i in late]
        for number, one in enumerate(found, 1):
            name = f"bed-{rows[0][0].id}-{number}.3mf"
            target = ctx.artifact_path("outputs", "beds", name)
            write_bytes_atomic(target, write_3mf(one, [p.name for p, _, _ in pieces]))
            parts = [
                BedPart(
                    part_id=pieces[p.index][0].id,
                    name=pieces[p.index][0].name,
                    outline=[(round(x + p.x, 2), round(y + p.y, 2)) for x, y in silhouette(p.lying)],
                    height=q(round(p.lying.height, 2), "mm"),
                )
                for p in one.placed
            ]
            beds.append(BedOut(path=store.relative(target), material=rows[0][0].name, parts=parts))
    if not beds:
        raise ValidationFailed("there is nothing to put on the bed", {"problems": left_out})
    return ArrangeOut(
        bed_x=plan.printer.bed_x, bed_y=plan.printer.bed_y, beds=beds, left_out=left_out, notes=NOTES
    )
