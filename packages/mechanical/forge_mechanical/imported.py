"""Parts from the user's own files: STEP models and SVG drawings.

Such a file can come from anywhere, so nothing in it is trusted. Fixed scripts open it, in the same sandbox
that isolates scripts written by an AI.
"""

from collections.abc import Callable
from pathlib import Path
from typing import Literal

from build123d.topology import Shape
from forge_core.errors import SandboxViolation, ValidationFailed
from forge_core.schemas import Params
from forge_core.units import q

from forge_mechanical.sandbox import run_script

FileKind = Literal["step", "svg"]
KINDS: dict[str, FileKind] = {".step": "step", ".stp": "step", ".svg": "svg"}
MAX_BYTES: dict[FileKind, int] = {"step": 40_000_000, "svg": 3_000_000}
SCRIPTS: dict[FileKind, str] = {
    kind: Path(__file__).with_name(f"_open_{kind}.py").read_text() for kind in ("step", "svg")
}
_DEFAULTS: dict[FileKind, Params] = {
    "step": {"scale": 1.0},
    "svg": {"width": q("50 mm"), "thickness": q("3 mm"), "wall": q("0 mm"), "base": q("0 mm")},
}


def file_kind(name: str) -> FileKind:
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
    if kind == "svg" and b"<svg" not in data[:200_000]:
        raise ValidationFailed("this isn't an SVG drawing, although its name says so")


def open_file(path: Path, parameters: Params, cancelled: Callable[[], bool]) -> tuple[Shape, Params]:
    """Make the part. Returns it with the full parameter set, defaults included."""
    kind = file_kind(path.name)
    if unknown := sorted(set(parameters) - set(_DEFAULTS[kind])):
        raise ValidationFailed(f"it has no parameter {', '.join(unknown)}", {"known": [*_DEFAULTS[kind]]})
    full = {**_DEFAULTS[kind], **parameters}
    try:
        return run_script(SCRIPTS[kind], full, cancelled=cancelled, file=path).shape, full
    except ValidationFailed as exc:
        why = exc.message.removeprefix("script failed: ").partition(": ")
        text = why[2] if why[0].isidentifier() and why[2] else exc.message
        raise ValidationFailed(f"the file can't be used: {text}", exc.details) from exc
    except SandboxViolation as exc:
        if exc.details.get("reason") in ("timeout", "memory", "crash"):
            raise ValidationFailed("the file is too complicated to open", exc.details) from exc
        raise
