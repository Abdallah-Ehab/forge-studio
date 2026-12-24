"""Parts made from the user's own files: a STEP model from a maker's page, or an SVG drawing."""

import uuid
from typing import Self

from forge_core.errors import NotFound, ValidationFailed
from forge_core.files import write_bytes_atomic
from forge_core.schemas import Id, Model, Params, RelPath, Stage
from forge_core.store import ProjectStore
from forge_core.units import Mass
from forge_mechanical.imported import SPUN, file_kind, looks_right
from pydantic import Field, model_validator

from forge_tools.mechanical import PartOut, PartSource, build_part
from forge_tools.registry import ToolContext, tool

_FOLDER = ("mechanical", "imports")
_MAX_DRAWING = 200_000  # letters that an agent may write


def keep_file(store: ProjectStore, name: str, data: bytes, spin: bool = False) -> RelPath:
    """Save a file that the user chose, for `cad_import_file`. Only its ending is taken from its name."""
    kind = file_kind(name)
    if spin and kind == "step":
        raise ValidationFailed("only a drawing can be spun around")
    ending = ".step" if kind == "step" else SPUN if spin else ".svg"
    looks_right(kind, data)
    path = store.artifact_path(*_FOLDER, f"{uuid.uuid4().hex[:12]}{ending}")
    write_bytes_atomic(path, data)
    return store.relative(path)


class ImportFileIn(Model):
    part_id: Id
    name: str = Field(min_length=1, max_length=80)
    file: RelPath | None = Field(
        default=None, description="A .step or .svg file in the project's folder mechanical/imports"
    )
    drawing: str | None = Field(
        default=None,
        max_length=_MAX_DRAWING,
        description="Or an SVG drawing as text, that you made. Dark areas become material and white ones "
        "holes, in the order in which they are painted. Letters must be paths",
    )
    spin: bool = Field(
        default=False,
        description="Spin the drawing around an upright axis at its left, as on a potter's wheel: draw the "
        "right half of the cross-section of a bowl, vase, knob or bottle",
    )
    parameters: Params = Field(
        default_factory=dict,
        description="For a STEP model: scale. For a drawing: width, thickness, wall (above 0 makes only a "
        "wall around it, as for a cookie cutter) and base (a plate below it), each with a unit. When spun: "
        "width (of the drawing, half of the part) and inner_radius (from the axis to the drawing)",
    )
    material: str | None = Field(default=None, description="Sets the density used for the mass")
    mass: Mass | None = Field(default=None, description="Known mass, instead of computing it")

    @model_validator(mode="after")
    def _one(self) -> Self:
        if (self.file is None) == (self.drawing is None):
            raise ValueError("give either file or drawing")
        return self


@tool(
    name="cad_import_file",
    title="Make a part from a file",
    read_only=False,
    destructive=False,
    stage=Stage.MECH_DESIGN,
    long_running=True,
)
def cad_import_file(ctx: ToolContext, inp: ImportFileIn) -> PartOut:
    """Make a part from the user's STEP model or an SVG drawing. It's centred and stands on z=0. Its shape
    stays as in the file, but its size can be changed, and it can be drilled, joined, printed and simulated
    like any other part. It does not place the part in the assembly."""
    store = ctx.project
    try:
        store.load_part(inp.part_id)
    except NotFound:
        pass
    else:
        raise ValidationFailed(f"part {inp.part_id!r} already exists")
    if inp.drawing is not None:
        file = keep_file(store, "drawing.svg", inp.drawing.encode(), inp.spin)
    else:
        file = inp.file or ""
        path = store.resolve(file)
        if path.parent != store.resolve("/".join(_FOLDER)) or not path.is_file():
            raise NotFound(f"there is no file {file!r} in mechanical/imports")
        data = path.read_bytes()
        looks_right(file_kind(path.name), data)
        if inp.spin and file_kind(path.name) != "spun":
            file = keep_file(store, path.name, data, spin=True)
            path.unlink()
    source = PartSource(file=file, parameters=inp.parameters, material=inp.material, mass=inp.mass)
    try:
        out = build_part(ctx, inp.part_id, inp.name, source, None)
    except Exception:
        if inp.drawing is not None:  # nothing else can use what was saved just now
            store.resolve(file).unlink(missing_ok=True)
        raise
    ctx.emit("cad.part_created", out.part)
    return out
