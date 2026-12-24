"""Parts from the user's own files: STEP models and SVG drawings.

Such a file can come from anywhere, so nothing in it is trusted. Fixed scripts open it, in the same sandbox
that isolates scripts written by an AI.
"""

import tempfile
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Literal

from build123d.topology import Shape
from forge_core.errors import SandboxViolation, ValidationFailed
from forge_core.schemas import Params
from forge_core.units import q

from forge_mechanical.sandbox import SandboxLimits, open_untrusted

FileKind = Literal["step", "svg", "spun"]
KINDS: dict[str, FileKind] = {".step": "step", ".stp": "step", ".svg": "svg"}
SPUN = ".spun.svg"
"""How the name of a drawing ends that is spun around instead of made thick."""
MAX_BYTES: dict[FileKind, int] = {"step": 40_000_000, "svg": 3_000_000, "spun": 3_000_000}
SCRIPTS: dict[FileKind, str] = {
    kind: Path(__file__).with_name(f"_open_{kind}.py").read_text() for kind in ("step", "svg", "spun")
}
_DEFAULTS: dict[FileKind, Params] = {
    "step": {"scale": 1.0},
    "svg": {"width": q("50 mm"), "thickness": q("3 mm"), "wall": q("0 mm"), "base": q("0 mm")},
    "spun": {"width": q("25 mm"), "inner_radius": q("0 mm")},
}


def file_kind(name: str) -> FileKind:
    if name.lower().endswith(SPUN):
        return "spun"
    kind = KINDS.get(Path(name).suffix.lower())
    if kind is None:
        why = ""
        if name.lower().endswith((".stl", ".3mf", ".obj")):
            why = (
                ". This one holds only triangles, not the real shape; look for a STEP file of the same thing"
            )
        raise ValidationFailed(f"Forge opens STEP models (.step, .stp) and drawings (.svg){why}")
    return kind


def looks_right(kind: FileKind, data: bytes) -> None:
    """Early and clear words for files that can't work. This isn't a safety check."""
    if len(data) > MAX_BYTES[kind]:
        raise ValidationFailed(f"the file is larger than {MAX_BYTES[kind] // 1_000_000} MB")
    start = data[:4096]
    if kind == "step" and b"ISO-10303-21" not in start:
        raise ValidationFailed("this isn't a STEP file, although its name says so")
    if kind != "step" and b"<svg" not in data[:200_000]:
        raise ValidationFailed("this isn't an SVG drawing, although its name says so")


def open_file(path: Path, parameters: Params, cancelled: Callable[[], bool]) -> tuple[Shape, Params]:
    """Make the part. Returns it with the full parameter set, defaults included."""
    kind = file_kind(path.name)
    if unknown := sorted(set(parameters) - set(_DEFAULTS[kind])):
        raise ValidationFailed(f"it has no parameter {', '.join(unknown)}", {"known": [*_DEFAULTS[kind]]})
    full = {**_DEFAULTS[kind], **parameters}
    try:
        return open_untrusted(SCRIPTS[kind], path, full, cancelled=cancelled).shape, full
    except ValidationFailed as exc:
        why = exc.message.removeprefix("script failed: ").partition(": ")
        text = why[2] if why[0].isidentifier() and why[2] else exc.message
        raise ValidationFailed(f"the file can't be used: {text}", exc.details) from exc
    except SandboxViolation as exc:
        if exc.details.get("reason") in ("timeout", "memory", "crash"):
            raise ValidationFailed("the file is too complicated to open", exc.details) from exc
        raise


SHAPES_S = 60.0  # to open and measure shapes from a project file, and 2 s more for each


def check_shapes(shapes: dict[str, bytes]) -> None:
    """Raise ValidationFailed if one of these BREP files can't be opened and measured. The message has its
    key."""
    if not shapes:
        return
    with tempfile.TemporaryDirectory(prefix="forge-shapes-") as folder:
        packed = Path(folder) / "shapes.zip"
        with zipfile.ZipFile(packed, "w") as archive:
            for name, data in shapes.items():
                archive.writestr(name, data)
        limits = SandboxLimits(wall_s=SHAPES_S + 2 * len(shapes))
        try:
            open_untrusted(Path(__file__).with_name("_check_shapes.py").read_text(), packed, limits=limits)
        except ValidationFailed as exc:
            raise ValidationFailed(exc.message.removeprefix("script failed: ValueError: ")) from exc
        except SandboxViolation as exc:
            if exc.details.get("reason") == "no_bwrap":
                raise ValidationFailed(
                    "bubblewrap (bwrap) must be installed to open 3D parts safely"
                ) from exc
            raise ValidationFailed("a 3D part in it can't be opened") from exc
