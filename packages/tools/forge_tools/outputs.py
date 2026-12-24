"""Packs a project's files into one ZIP. It needs no AI model, so the app offers it as a button."""

import csv
import io
import tempfile
import zipfile
from collections import Counter
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Annotated, Literal

from forge_core.errors import NotFound, ValidationFailed
from forge_core.files import write_bytes_atomic
from forge_core.schemas import Circuit, Id, Model, Part, PrintPlan, RelPath
from forge_core.units import Quantity
from forge_mechanical.geometry import write_assembly_glb, write_step, write_stl
from forge_parts.library import get_part
from pydantic import Field

from forge_tools.boards import board_files, export_project, load_board
from forge_tools.breadboards import breadboard_for, breadboard_page, load_breadboard
from forge_tools.firmware import sketches
from forge_tools.guide import guide_page
from forge_tools.mechanical import part_shape
from forge_tools.printing import current_parts, is_printed, quantities
from forge_tools.registry import ToolContext, tool

Content = Literal["print", "cad", "circuit", "board", "code", "parts_list", "guide"]
ALL: tuple[Content, ...] = ("print", "cad", "circuit", "board", "code", "parts_list", "guide")
COLUMNS = (
    "Quantity", "Name", "Get it by", "Used as", "Value or material", "Manufacturer", "Part number", "Data",
    "Link",
)  # fmt: skip


class OutputsExportIn(Model):
    contents: Annotated[list[Content], Field(min_length=1)] = Field(
        default_factory=lambda: list(ALL),
        description="print: one STL in mm per printable part. cad: a STEP file per part and a GLB of the "
        "assembly. circuit: a KiCad project. board: Gerber files and drawings of the circuit board. code: "
        "an Arduino sketch per microcontroller. parts_list: a CSV of everything to buy or make. guide: a "
        "page that shows how to build it, and the breadboard plan if there is one",
    )
    part_ids: Annotated[list[Id], Field(min_length=1)] | None = Field(
        default=None, description="For `print` only: these parts instead of every printed part"
    )


class OutputsExportOut(Model):
    path: RelPath = Field(description="The ZIP file")
    files: list[str] = Field(description="What the ZIP holds")
    notes: list[str] = Field(description="What was left out, and why")


def _written(write: Callable[[Path], None], suffix: str) -> bytes:
    """What `write` puts in a file. Two exports at once must not share one."""
    with tempfile.TemporaryDirectory(prefix="forge-export-") as folder:
        path = Path(folder, f"file{suffix}")
        write(path)
        return path.read_bytes()


def _cell(value: object) -> str:
    """Text for a spreadsheet, which would run a cell that starts with one of these as a formula."""
    text = str(value)
    return f"'{text}" if text.startswith(("=", "+", "-", "@", "\t", "\r")) else text


def parts_list(circuit: Circuit, parts: list[Part], counts: Counter[Id], plan: PrintPlan) -> str:
    """Everything the design needs, as CSV. Equal electronic components share a row."""
    table = io.StringIO()
    out = csv.writer(table)
    out.writerow(COLUMNS)

    def component(quantity: int, used_as: str, value: str, component_id: str, fallback: str) -> None:
        try:
            c = get_part(component_id)
        except NotFound:
            row = [quantity, fallback, "buying", used_as, value, "", "", "not in the library", ""]
        else:
            link = c.datasheet_url or next(iter(c.source_urls), "")
            maker, number = c.manufacturer or "", c.mpn or ""
            row = [quantity, c.name, "buying", used_as, value, maker, number, c.verification, link]
        out.writerow([_cell(x) for x in row])

    groups: dict[tuple[str, str], list[str]] = {}
    for item in circuit.components:
        value = item.value
        text = f"{value.value:g} {value.unit}" if isinstance(value, Quantity) else str(value or "")
        groups.setdefault((item.component_id, text), []).append(item.ref)
    for (component_id, value), refs in groups.items():
        component(len(refs), " ".join(refs), value, component_id, component_id)

    in_circuit = {item.component_id for item in circuit.components}
    for part in parts:
        quantity = counts[part.id]
        if not quantity or part.component_id in in_circuit:  # a motor is already listed with the circuit
            continue
        if part.component_id:
            component(quantity, part.id, part.material or "", part.component_id, part.name)
            continue
        how = "3D printing" if is_printed(plan, part) else "buying or machining"
        row = [quantity, part.name, how, part.id, part.material or "", "", "", "", ""]
        out.writerow([_cell(x) for x in row])
    return table.getvalue()


@tool(
    name="outputs_export", title="Export project files", read_only=True, destructive=False, long_running=True
)
def outputs_export(ctx: ToolContext, inp: OutputsExportIn) -> OutputsExportOut:
    """Pack the current design into one ZIP: STL files for 3D printing, STEP files for CAD programs, a KiCad
    project, the circuit board, the code of the microcontrollers and a parts list. The user can do the same
    with the app's Download files button. It works at any stage and doesn't change the design. Kinds the
    project has no data for are left out and named in `notes`. It doesn't check whether a part can be printed
    well: that is print_check_parts."""
    store = ctx.project
    wanted = set(inp.contents)
    circuit, assembly, parts = store.load_circuit(), store.load_assembly(), current_parts(store)
    counts, plan = quantities(store, parts), store.load_print_plan()
    if inp.part_ids and (unknown := sorted(set(inp.part_ids) - {p.id for p in parts})):
        raise NotFound(f"no part {unknown[0]!r}", {"known": [p.id for p in parts]})
    printed = [p.id for p in parts if is_printed(plan, p) and (not inp.part_ids or p.id in inp.part_ids)]
    notes: list[str] = []
    files: dict[str, bytes] = {}

    if wanted & {"print", "cad"} and not parts:
        notes.append("There are no 3D parts yet.")
    shapes = {}
    for n, part in enumerate(parts if wanted & {"print", "cad"} else []):
        ctx.check_cancelled()
        ctx.progress(0.8 * n / len(parts), f"exporting {part.name}")
        shape = shapes[part.id] = part_shape(store, part.id)
        if "cad" in wanted:
            files[f"cad/{part.id}.step"] = _written(partial(write_step, shape), ".step")
        if part.id in printed and "print" in wanted:
            amount = f"_x{counts[part.id]}" if counts[part.id] > 1 else ""
            files[f"print/{part.id}{amount}.stl"] = _written(partial(write_stl, shape), ".stl")
    if "print" in wanted and parts:
        asked = [p for p in parts if not inp.part_ids or p.id in inp.part_ids]
        left = [p.name for p in asked if p.id not in printed]
        if left:
            notes.append(f"No STL, because they are bought or not plastic: {', '.join(left)}.")
    if "cad" in wanted and assembly.instances:
        files["cad/assembly.glb"] = _written(partial(write_assembly_glb, assembly, shapes), ".glb")

    ctx.check_cancelled()
    if "circuit" in wanted:
        if circuit.components:
            folder = ctx.artifact_path("electronics", "kicad", "x").parent
            exported, missing = export_project(store, circuit, folder)
            notes += [missing] if missing else []
            for path in exported:
                files[f"circuit/{path.relative_to(folder).as_posix()}"] = path.read_bytes()
        else:
            notes.append("There is no circuit yet.")
    if "board" in wanted and (load_board(store) or inp.contents == ["board"]):
        ctx.progress(0.85, "writing the circuit board")
        made, remarks = board_files(ctx, circuit)
        files |= {f"board/{name}": data for name, data in made.items()}
        notes += remarks
    if "code" in wanted:
        code = sketches(store)
        files |= {f"code/{ref}/{ref}.ino": path.read_bytes() for ref, path in code.items()}
        if not code:
            notes.append("There is no code yet.")
    if "parts_list" in wanted and (circuit.components or parts):
        # The mark at the start makes Excel read the file as UTF-8.
        files["parts_list.csv"] = parts_list(circuit, parts, counts, plan).encode("utf-8-sig")
    if "guide" in wanted and (circuit.components or parts):
        files["build-guide.html"] = guide_page(ctx)
    if "guide" in wanted and load_breadboard(store):
        if saved := breadboard_for(store, circuit):
            page = breadboard_page(store.load_project().name, saved.plan)
            files["breadboard.html"] = page.encode()
        else:
            notes.append("No breadboard plan: it belongs to a draft or to an older circuit.")
    if not files:
        raise ValidationFailed("there is nothing to export yet", {"problems": notes})

    data = io.BytesIO()
    with zipfile.ZipFile(data, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in sorted(files.items()):
            archive.writestr(name, content)
    kind = "files" if wanted == set(ALL) else "-".join(c for c in ALL if c in wanted)
    target = ctx.artifact_path("outputs", f"{store.id}-{kind}.zip")
    write_bytes_atomic(target, data.getvalue())
    ctx.progress(1.0, "done")
    return OutputsExportOut(path=store.relative(target), files=sorted(files), notes=notes)
