"""Copies of a whole project: as a new project, or as one file for a backup or another computer.

Only a person makes and opens them, over REST. There is no tool for it, so agents can't.

What comes along is the design. Approvals never do: they are signed for one project, and the file has no place
for them. The history stays behind too. It would show old approvals, and a file could put words in the user's
mouth or bring results that nobody calculated. Exports and results can be made again.

A file is untrusted. Only files that a project can have are taken from it, each one is checked and written
again by Forge, and nothing in it is run. Its scripts run later like those of an agent, in the sandbox. Its
shapes are read by OpenCascade outside of it, as those that come from the sandbox are.
"""

import io
import json
import re
import stat
import struct
import time
import zipfile
import zlib
from collections.abc import Iterator, Mapping
from contextlib import ExitStack, contextmanager
from typing import Annotated, Any, Literal

from forge_core.errors import Conflict, ForgeError, NotFound, ValidationFailed
from forge_core.event_types import BoardChanged, BreadboardChanged, FirmwareChanged, RequirementsChanged
from forge_core.files import file_lock, write_bytes_atomic
from forge_core.schemas import (
    Assembly,
    Circuit,
    Id,
    Model,
    Part,
    PartExports,
    PrintPlan,
    Project,
    ProjectKind,
    Requirement,
    Stage,
)
from forge_core.store import ProjectStore, Workspace
from forge_core.workflow import without_approvals
from forge_electronics.board import Board
from forge_mechanical.assembly import validate_joints
from forge_mechanical.enclosure import CaseContents
from forge_mechanical.imported import MAX_BYTES, check_shapes, file_kind, looks_right
from forge_mechanical.stdlib import GENERATORS
from forge_parts import get_part
from forge_parts.own import own_parts, remove_own, save_own
from pydantic import BaseModel, Field, ValidationError

from forge_tools.bench import Bench
from forge_tools.breadboards import Saved as SavedBreadboard
from forge_tools.fastenings import Fastenings
from forge_tools.firmware import sketches
from forge_tools.machine import Links
from forge_tools.parts import SaveOwnIn, described, make_own

SUFFIX = ".forge"
MAX_PACKED = 128 * 1024 * 1024
MAX_UNPACKED = 384 * 1024 * 1024
MAX_FILES = 5000
MAX_RATIO = 100  # designs shrink to a third or a tenth
_ALWAYS_FINE = 1024 * 1024  # small files may shrink more
_MAX_TEXT = 16 * 1024 * 1024
_MAX_DIRECTORY = 2 * 1024 * 1024
_WAIT_S = 5.0

_INFO = "project.json"
_CIRCUIT, _BENCH, _ASSEMBLY = "electronics/circuit.json", "electronics/bench.json", "mechanical/assembly.json"
_BOARD, _BREADBOARD, _PRINT = "electronics/board.json", "electronics/breadboard.json", "mechanical/print.json"
_DATA: dict[str, type[Model]] = {
    _CIRCUIT: Circuit,
    _BENCH: Bench,
    _BOARD: Board,
    _BREADBOARD: SavedBreadboard,
    _ASSEMBLY: Assembly,
    _PRINT: PrintPlan,
    "mechanical/case.json": CaseContents,
    "mechanical/fastenings.json": Fastenings,
    "mechanical/machine.json": Links,
}
_NAME = r"([A-Za-z0-9][A-Za-z0-9._-]{0,127})"
_PART = re.compile(rf"mechanical/parts/{_NAME}\.(json|py)")
_SHAPE = re.compile(rf"mechanical/exports/{_NAME}\.(brep|glb)")
_IMPORT = re.compile(r"mechanical/imports/[A-Za-z0-9]{1,64}\.(step|svg|spun\.svg)")
_CODE = re.compile(r"firmware/([A-Za-z0-9_-]{1,128})/\1\.ino")
# While somebody holds one of these, the project is changing.
_LOCKS = (
    "workflow", "project", "parts", "circuit", "assembly", "print", "bench", "board", "breadboard",
    "firmware", "machine",
)  # fmt: skip


class ProjectInfo(Model):
    """`project.json` in a project file. It can't say that anything was approved."""

    format: Literal[1] = 1
    name: Annotated[str, Field(min_length=1, max_length=100)]
    description: str = ""
    kind: ProjectKind = "full"
    stage: Literal[Stage.INTAKE, Stage.REQUIREMENTS, Stage.CONCEPT] = Stage.INTAKE
    stale_stages: list[Stage] = Field(default_factory=list)
    requirements: list[Requirement] = Field(default_factory=list)
    own_parts: Annotated[list[SaveOwnIn], Field(max_length=500)] = Field(
        default_factory=list, description="The user's own parts that the design needs"
    )


class MadeProject(Model):
    project: Project
    notes: list[str] = Field(description="What the user should know about it")


type Content = dict[str, Model | bytes]
"""The files of a design by path, checked: data as models, the rest as it is."""


# --- Reading a project ----------------------------------------------------------------------------


@contextmanager
def _at_rest(store: ProjectStore) -> Iterator[None]:
    """While nothing in the project changes. It takes all locks or none, so it never waits for a tool that
    waits for it."""
    give_up = time.monotonic() + _WAIT_S
    while True:
        with ExitStack() as held:
            try:
                for name in _LOCKS:
                    held.enter_context(file_lock(store.root / ".forge" / f"{name}.lock", wait=False))
            except BlockingIOError:
                pass
            else:
                yield
                return
        if time.monotonic() > give_up:
            raise Conflict("something is still working on this project; try again when it has finished")
        time.sleep(0.05)


def _read(store: ProjectStore, path: str) -> bytes | None:
    file = store.root / path
    if file.resolve() != file:
        raise ValidationFailed(f"{path} is a link to another place, so Forge doesn't copy it")
    if not file.is_file():
        return None
    if file.stat().st_size > _limit(path):
        raise ValidationFailed(f"{path} is too large to copy")
    return file.read_bytes()


def _collect(store: ProjectStore) -> tuple[ProjectInfo, Content]:
    paths = list(_DATA)
    with _at_rest(store):
        project = store.load_project()
        for part in store.list_parts():
            paths += [f"mechanical/parts/{part.id}.{kind}" for kind in ("json", "py")]
            paths += [f"mechanical/exports/{part.id}.{kind}" for kind in ("brep", "glb")]
            paths += [part.file] if part.file else []
        paths += [f"firmware/{ref}/{ref}.ino" for ref in sketches(store)]
        found = {path: data for path in paths if (data := _read(store, path)) is not None}
        requirements = store.load_requirements()
    stage, stale = without_approvals(project)
    info = ProjectInfo.model_validate(
        {
            "name": project.name[:100],
            "description": project.description,
            "kind": project.kind,
            "stage": stage,
            "stale_stages": stale,
            "requirements": requirements,
        }
    )
    return info, _checked(found)


# --- Checking it ----------------------------------------------------------------------------------


def _limit(path: str) -> int:
    if found := _IMPORT.fullmatch(path):
        return MAX_BYTES[file_kind(found[0])]
    return MAX_UNPACKED if _SHAPE.fullmatch(path) else _MAX_TEXT


def _known(path: str) -> bool:
    return path in _DATA or any(p.fullmatch(path) for p in (_PART, _SHAPE, _CODE, _IMPORT))


def _json(data: bytes, path: str) -> Any:
    def refuse(number: str) -> None:
        raise ValueError(f"{number} is not a number")

    try:
        raw = json.loads(data, parse_constant=refuse)
        json.dumps(raw, allow_nan=False)  # 1e999 is infinite too
        return raw
    except (ValueError, RecursionError) as exc:
        raise ValidationFailed(f"{path} is damaged") from exc


def _model[M: BaseModel](model: type[M], raw: Any, path: str) -> M:
    try:
        return model.model_validate(raw)
    except ValidationError as exc:
        errors = exc.errors(include_url=False, include_context=False, include_input=False)
        raise ValidationFailed(
            f"{path} is damaged, or a newer version of Forge made it", {"errors": errors[:5]}
        ) from exc


def _renamed(raw: Any, names: Mapping[str, str]) -> Any:
    """The data with other ids for some components of the parts library."""
    if isinstance(raw, dict):
        return {
            k: names.get(v, v) if k == "component_id" and isinstance(v, str) else _renamed(v, names)
            for k, v in raw.items()
        }
    return [_renamed(item, names) for item in raw] if isinstance(raw, list) else raw


def _checked(files: Mapping[str, bytes], names: Mapping[str, str] | None = None) -> Content:
    """Check every file, and that they fit together. `names` are new ids for the user's own parts."""
    out: Content = {}
    for path, data in files.items():
        part = _PART.fullmatch(path)
        model = Part if part and part[2] == "json" else _DATA.get(path)
        if model:
            raw = _json(data, path)
            out[path] = _model(model, _renamed(raw, names) if names else raw, path)
        elif path.endswith(".glb"):
            _check_glb(data, path)
            out[path] = data
        elif _IMPORT.fullmatch(path):
            looks_right(file_kind(path), data)  # only the sandbox opens it
            out[path] = data
        else:
            try:
                data.decode("utf-8")  # shapes are text as well
            except UnicodeDecodeError as exc:
                raise ValidationFailed(f"{path} is damaged") from exc
            out[path] = data
    _check_parts(out)
    bench, plan = out.get(_BENCH), out.get(_BREADBOARD)
    if isinstance(bench, Bench):
        bench.undo, bench.redo = [], []
        if names and _CIRCUIT in files:
            before = _model(Circuit, _json(files[_CIRCUIT], _CIRCUIT), _CIRCUIT).design_hash()
            after = out[_CIRCUIT]
            if isinstance(after, Circuit) and bench.copied_from == before:
                bench.copied_from = after.design_hash()
    if isinstance(plan, SavedBreadboard) and not 1 <= plan.plan.boards <= 2:
        raise ValidationFailed(f"{_BREADBOARD} is damaged")
    return out


def _check_parts(content: Content) -> None:
    parts = {f.id: f for f in content.values() if isinstance(f, Part)}
    used = {part.file for part in parts.values()}
    for path in content:
        found = _PART.fullmatch(path) or _SHAPE.fullmatch(path)
        if (found and found[1] not in parts) or (_IMPORT.fullmatch(path) and path not in used):
            raise ValidationFailed(f"{path} belongs to no part")
    for part_id, part in parts.items():
        script, glb = f"mechanical/parts/{part_id}.py", f"mechanical/exports/{part_id}.glb"
        wrong = f"the part {part_id!r} is damaged"
        if content.get(f"mechanical/parts/{part_id}.json") is not part:
            raise ValidationFailed(wrong)
        if part.script_path != (script if script in content else None):
            raise ValidationFailed(wrong)
        if part.file is not None and (part.file not in content or not _IMPORT.fullmatch(part.file)):
            raise ValidationFailed(wrong)
        if part.generator is not None and part.generator not in GENERATORS:
            raise ValidationFailed(f"{part.name} was made by a newer version of Forge")
        part.exports = PartExports(glb=glb if glb in content else None)
        _check_made_of(parts, part_id, wrong)
        whole, seen = part, {part_id}
        while whole.piece:
            if whole.piece.of not in parts or whole.piece.of in seen:
                raise ValidationFailed(wrong)
            whole = parts[whole.piece.of]
            seen.add(whole.id)
    assembly = content.get(_ASSEMBLY)
    if isinstance(assembly, Assembly):
        if missing := {i.part_id for i in assembly.instances} - parts.keys():
            raise ValidationFailed(f"the part {min(missing)!r} is missing")
        validate_joints(assembly)


def _check_made_of(parts: Mapping[str, Part], part_id: str, wrong: str) -> None:
    """Whatever it's made of must be there, and nothing may be made of itself."""
    seen, layer = 0, {part_id}
    while layer:
        layer = {
            used for i in layer if (made := parts[i].combined) for used in (made.first, made.second)
        }  # fmt: skip
        seen += 1
        if part_id in layer or layer - parts.keys() or seen > len(parts):
            raise ValidationFailed(wrong)


def _check_glb(data: bytes, path: str) -> None:
    """A browser loads this. It must hold everything itself, or the browser would fetch the rest from
    wherever the file says."""

    def links(item: Any) -> bool:
        if isinstance(item, dict):
            return "uri" in item or any(links(v) for v in item.values())
        return isinstance(item, list) and any(links(v) for v in item)

    try:
        magic, version, _, length, kind = struct.unpack_from("<4sIII4s", data)
        good = magic == b"glTF" and version == 2 and kind == b"JSON" and 20 + length <= len(data)
        if good and not links(_json(data[20 : 20 + length], path)):
            return
    except (struct.error, RecursionError):
        pass
    raise ValidationFailed(f"{path} is damaged")


# --- Making a project -----------------------------------------------------------------------------


def _free_name(workspace: Workspace, name: str, ending: str = "") -> str:
    """`name`, or with a number if a project has it. With an `ending`, `name (ending)`."""
    taken = {p.name for p in workspace.list()}
    number = 1
    while True:
        words = [ending] if ending else []
        words += [str(number)] if number > 1 else []
        tail = f" ({' '.join(words)})" if words else ""
        if (wanted := name[: 100 - len(tail)].rstrip() + tail) not in taken:
            return wanted
        number += 1


def _place(workspace: Workspace, name: str, info: ProjectInfo, content: Content) -> ProjectStore:
    def fill(store: ProjectStore, project: Project) -> list[tuple[str, BaseModel]]:
        project.kind, project.stage, project.stale_stages = info.kind, info.stage, info.stale_stages
        for path, item in content.items():
            data = item if isinstance(item, bytes) else (item.model_dump_json(indent=2) + "\n").encode()
            write_bytes_atomic(store.resolve(path), data)
        store.save_requirements(info.requirements)
        return _events(info, content)

    return workspace.create(name, info.description, "user", fill)


def _events(info: ProjectInfo, content: Content) -> list[tuple[str, BaseModel]]:
    """What the page needs to show the design, as if it had all been made just now."""
    out: list[tuple[str, BaseModel]] = []
    if info.requirements:
        out.append(("requirements.changed", RequirementsChanged(requirements=info.requirements)))
    circuit, assembly, plan = content.get(_CIRCUIT), content.get(_ASSEMBLY), content.get(_PRINT)
    if isinstance(circuit, Circuit):
        out += [("circuit.component_added", c) for c in circuit.components]
        out += [("circuit.net_connected", n) for n in circuit.nets]
    code = [found[1] for path in content if (found := _CODE.fullmatch(path))]
    out += [("firmware.changed", FirmwareChanged(ref=ref, exists=True)) for ref in code]
    if _BOARD in content:
        out.append(("board.changed", BoardChanged(what="copied")))
    if _BREADBOARD in content:
        out.append(("breadboard.changed", BreadboardChanged(what="copied")))
    out += [("cad.part_created", part) for part in content.values() if isinstance(part, Part)]
    if isinstance(assembly, Assembly):
        out.append(("assembly.changed", assembly))
    if isinstance(plan, PrintPlan):
        out.append(("print.changed", plan))
    return out


def _components(content: Content) -> set[Id]:
    """Every part of the library that the design uses."""
    bench, circuits = content.get(_BENCH), [content.get(_CIRCUIT)]
    if isinstance(bench, Bench):
        circuits += [bench.circuit, bench.base]
    used = {
        c.component_id for circuit in circuits if isinstance(circuit, Circuit) for c in circuit.components
    }
    return used | {p.component_id for p in content.values() if isinstance(p, Part) and p.component_id}


def _unknown(content: Content) -> list[str]:
    missing = []
    for part_id in sorted(_components(content)):
        try:
            get_part(part_id)
        except NotFound:
            missing.append(part_id)
    if not missing:
        return []
    return [f"Forge doesn't know these parts here, so it can't simulate them: {', '.join(missing)}."]


def copy_project(workspace: Workspace, project_id: Id) -> MadeProject:
    """A new project with the same design. The original stays as it is."""
    info, content = _collect(workspace.open(project_id))
    store = _place(workspace, _free_name(workspace, info.name, "copy"), info, content)
    return MadeProject(project=store.load_project(), notes=_unknown(content))


# --- One file -------------------------------------------------------------------------------------


def pack_project(store: ProjectStore) -> bytes:
    """The project as one file: a ZIP with the design and the user's own parts that it needs."""
    info, content = _collect(store)
    mine = own_parts()
    for part_id in sorted(_components(content) & mine.keys()):
        try:
            info.own_parts.append(described(mine[part_id]))
        except (ForgeError, ValidationError):
            continue  # like a part that is gone; whoever opens the file is told
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for path, item in [(_INFO, info), *content.items()]:
            # Always the same date, because the real one is nobody's business.
            entry = zipfile.ZipInfo(path, (1980, 1, 1, 0, 0, 0))
            entry.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(entry, item if isinstance(item, bytes) else item.model_dump_json(indent=2))
    data = out.getvalue()
    _unpack(data)  # a backup that can't be opened is worse than none
    return data


def _check_directory(data: bytes) -> None:
    """Look at the end of the ZIP before Python reads its list of files, which could be millions long."""
    end = data[-22:]
    if len(end) < 22 or not end.startswith(b"PK\5\6") or data[-42:-38] == b"PK\6\7":
        raise ValidationFailed("this is not a Forge project file")
    count, size = struct.unpack_from("<HI", end, 10)
    if count > MAX_FILES or size > _MAX_DIRECTORY:
        raise ValidationFailed("the file holds too many files")


def _unpack(data: bytes) -> dict[str, bytes]:
    if len(data) > MAX_PACKED:
        raise ValidationFailed(f"the project is too large: a file can have {MAX_PACKED >> 20} MB")
    _check_directory(data)
    out: dict[str, bytes] = {}
    room = MAX_UNPACKED
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            entries = archive.infolist()
            if len(entries) > MAX_FILES:
                raise ValidationFailed("the file holds too many files")
            for entry in entries:
                path = entry.filename
                usual = entry.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                if (
                    (path != _INFO and not _known(path))
                    or path in out
                    or not usual
                    or entry.flag_bits & 1  # encrypted
                    or stat.S_ISLNK(entry.external_attr >> 16)
                ):
                    raise ValidationFailed(f"the file holds something that no project has: {path[:80]!r}")
                most = min(room, _limit(path))
                with archive.open(entry) as source:
                    content = source.read(most + 1)
                if len(content) > most:
                    raise ValidationFailed("the project in this file is too large")
                if len(content) > max(_ALWAYS_FINE, MAX_RATIO * entry.compress_size):
                    raise ValidationFailed(f"{path} is packed in a way that Forge doesn't do")
                out[path] = content
                room -= len(content)
    except (zipfile.BadZipFile, zlib.error, EOFError, NotImplementedError, struct.error, ValueError) as exc:
        raise ValidationFailed("the file is damaged") from exc
    if _INFO not in out:
        raise ValidationFailed("this is not a Forge project file")
    return out


def _same(a: BaseModel, b: BaseModel) -> bool:
    said = {"description", "notes", "source_urls"}  # words, which change nothing
    return a.model_dump(exclude=said) == b.model_dump(exclude=said)


def _settle_own(info: ProjectInfo, used: set[str]) -> tuple[list[Any], dict[str, str], list[str]]:
    """Which own parts from a file are new here, new ids for those whose name is taken by a part with other
    numbers, and what to tell the user. A part that is already here never changes."""
    here = dict(own_parts())
    new, names, notes = [], {}, []
    for wanted in info.own_parts:
        try:
            part = first = make_own(wanted)
            if part.id not in used:
                continue
            number = 1
            while part.id in here and not _same(here[part.id], part):
                number += 1
                part = make_own(wanted.model_copy(update={"name": f"{wanted.name[:32].rstrip()} {number}"}))
        except (ForgeError, ValidationError):
            continue  # this version doesn't know what it is like, which `_unknown` tells
        if part.id not in here:
            new.append(part)
            here[part.id] = part
            notes.append(f"“{part.name}” was added to your own parts.")
        if part.id != first.id:
            names[first.id] = part.id
            notes.append(
                f"You have another part named “{first.name}”, with other numbers. It stays as it is, and "
                f"this project uses “{part.name}”."
            )
    return new, names, notes


def open_project_file(workspace: Workspace, data: bytes) -> MadeProject:
    """A new project from a file that `pack_project` made, or that somebody claims it made."""
    files = _unpack(data)
    raw = _json(files.pop(_INFO), _INFO)
    if isinstance(raw, dict) and isinstance(raw.get("format"), int) and raw["format"] > 1:
        raise ValidationFailed("a newer version of Forge made this file; update Forge to open it")
    info = _model(ProjectInfo, raw, _INFO)
    new, names, notes = _settle_own(info, _components(_checked(files, {})))
    content = _checked(files, names)
    check_shapes({path: files[path] for path in content if path.endswith(".brep")})
    saved: list[str] = []
    try:
        for part in new:
            save_own(part, replace=False)
            saved.append(part.id)
        store = _place(workspace, _free_name(workspace, info.name), info, content)
    except BaseException:
        for part_id in saved:
            remove_own(part_id)
        raise
    return MadeProject(project=store.load_project(), notes=notes + _unknown(content))
