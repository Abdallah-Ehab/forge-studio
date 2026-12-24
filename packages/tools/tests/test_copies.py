import io
import json
import shutil
import struct
import threading
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from forge_core import workflow
from forge_core.errors import Conflict, ForgeError, GateLocked, ValidationFailed
from forge_core.schemas import Gate, Part, Piece, Stage
from forge_core.store import ProjectStore, Workspace
from forge_core.units import q
from forge_mechanical import sandbox
from forge_mechanical.sandbox import bwrap_path
from forge_parts.own import own_parts, remove_own
from forge_tools import ToolContext, call_tool, copies
from forge_tools.copies import copy_project, open_project_file, pack_project
from forge_tools.mechanical import mechanical_design_hash
from forge_tools.registry import all_tools

SCRIPT = "from build123d import Box\n\ndef build(size=20.0):\n    return Box(size, size, 5)\n"
needs_bwrap = pytest.mark.skipif(shutil.which("bwrap") is None, reason="bubblewrap isn't installed")


@pytest.fixture
def workspace(tmp_path: Path) -> Workspace:
    return Workspace(tmp_path / "projects")


def _call(workspace: Workspace, project: str | None, name: str, /, **args: Any) -> dict[str, Any]:
    return call_tool(name, args, ToolContext(workspace, project, actor="user"))


def _example(workspace: Workspace, example: str) -> ProjectStore:
    made = _call(workspace, None, "project_start_example", example_id=example)
    return workspace.open(made["project"]["id"])


def _by_hand(workspace: Workspace) -> ProjectStore:
    """A project whose concept is approved, with a part made by a script."""
    store = workspace.create("Box", "A box")
    workflow.start_by_hand(store, "mechanical", q("100 mm"))
    _call(workspace, store.id, "cad_create_part", part_id="base", name="Base", script=SCRIPT)
    _call(workspace, store.id, "assembly_add_part", id="base", part_id="base")
    return store


def _files(folder: Path) -> dict[str, bytes]:
    return {
        str(p.relative_to(folder)): p.read_bytes()
        for p in sorted(folder.rglob("*"))
        if p.is_file() and ".forge" not in p.parts
    }


def _design(store: ProjectStore) -> dict[str, Any]:
    """Everything that should be the same in a copy."""
    out: dict[str, Any] = {p: data for p, data in _files(store.root).items() if copies._known(p)}
    for path, data in out.items():
        if path.endswith(".json"):
            out[path] = json.loads(data)
    out["electronics/bench.json"] = {**out.get("electronics/bench.json", {}), "undo": [], "redo": []}
    for path in out:
        if path.startswith("mechanical/parts/") and path.endswith(".json"):
            out[path] = Part.model_validate(out[path]).model_dump(exclude={"exports": {"step", "stl"}})
    return out


def _elsewhere(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Workspace:
    """Another computer: other settings, another key and no projects."""
    monkeypatch.setenv("FORGE_CONFIG_DIR", str(tmp_path / "other-config"))
    return Workspace(tmp_path / "other-projects")


def _zip(files: dict[str, bytes], change: Callable[[zipfile.ZipInfo], None] | None = None) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in files.items():
            entry = zipfile.ZipInfo(name)
            entry.compress_type = zipfile.ZIP_DEFLATED
            if change:
                change(entry)
            archive.writestr(entry, data)
    return out.getvalue()


def _unzip(data: bytes) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        return {n: archive.read(n) for n in archive.namelist()}


def _changed(data: bytes, path: str, change: Callable[[Any], None]) -> bytes:
    files = _unzip(data)
    raw = json.loads(files[path])
    change(raw)
    return _zip({**files, path: json.dumps(raw).encode()})


def _refused(workspace: Workspace, data: bytes, match: str | None = None) -> None:
    before = _files(workspace.root) if workspace.root.exists() else {}
    own = own_parts()
    with pytest.raises(ValidationFailed, match=match):
        open_project_file(workspace, data)
    left = [p for p in workspace.root.iterdir() if p.name not in {q.split("/")[0] for q in before}]
    assert not left and _files(workspace.root) == before and own_parts() == own


# --- Copies ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "example", ["first-light", "weather-station", "sliding-gate", "car-barrier", "robot-car"]
)
def test_examples_survive_a_copy_and_a_file(
    tmp_path: Path, workspace: Workspace, monkeypatch: pytest.MonkeyPatch, example: str
) -> None:
    store = _example(workspace, example)
    if example == "first-light":
        _call(workspace, store.id, "breadboard_make")
        _call(workspace, store.id, "board_make")
    before = _files(store.root)
    made = copy_project(workspace, store.id)
    assert made.project.name == f"{store.load_project().name} (copy)" and not made.notes
    assert _files(store.root) == before
    copy = workspace.open(made.project.id)
    assert _design(copy) == _design(store)

    data = pack_project(store)
    assert _files(store.root) == before
    text = b"".join(_unzip(data).values())
    assert str(tmp_path).encode() not in text and str(Path.home()).encode() not in text
    there = _elsewhere(tmp_path, monkeypatch)
    opened = there.open(open_project_file(there, data).project.id)
    assert _design(opened) == _design(store)
    if store.list_parts():
        _call(there, opened.id, "machine_get")
    assert _call(there, opened.id, "bench_open")["circuit"]["components"]


@needs_bwrap
def test_no_approval_comes_along(
    tmp_path: Path, workspace: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _by_hand(workspace)
    assert store.load_project().approved_gates
    data = pack_project(store)
    copy = workspace.open(copy_project(workspace, store.id).project.id)
    # The old log can't be put back in either: it was signed for another project.
    shutil.copy(store.root / "decisions.log.jsonl", copy.root)
    assert store.list_decisions() == copy.list_decisions()
    assert workflow._signed_approvals(store)
    assert not workflow._signed_approvals(copy)
    (copy.root / "decisions.log.jsonl").unlink()
    there = _elsewhere(tmp_path, monkeypatch)
    opened = there.open(open_project_file(there, data).project.id)
    for made in (copy, opened):
        project = made.load_project()
        assert project.stage is Stage.CONCEPT and project.kind == "mechanical"
        assert project.stale_stages == [Stage.MECH_DESIGN, Stage.MECH_SIM, Stage.OUTPUTS]
        assert not (project.approved_gates or made.list_decisions() or made.list_proposals())
        assert not (made.list_runs() or workflow._signed_approvals(made))
        with pytest.raises(GateLocked):
            workflow.check_window(made, Stage.MECH_DESIGN)
        events = list(made.events.read())
        assert [e.seq for e in events] == list(range(1, len(events) + 1))
        assert events[0].type == "project.created" and {e.project_id for e in events} == {made.id}
        assert {e.type for e in events} == {
            "project.created", "requirements.changed", "cad.part_created", "assembly.changed",
        }  # fmt: skip
    # With the user's new approval, work goes on.
    workflow.start_by_hand(copy, "mechanical")
    part = _call(workspace, copy.id, "cad_update_part", part_id="base", parameters={"size": 30.0})["part"]
    assert part["bounding_box"]["max"]["value"][0] == pytest.approx(15)
    assert store.load_part("base").bounding_box != copy.load_part("base").bounding_box


def test_joints_pieces_and_print_settings_come_along(workspace: Workspace) -> None:
    def mm(first: float, *more: float) -> dict[str, Any]:
        return {"value": [first, *more] if more else first, "unit": "mm"}

    store = workspace.create("Box")
    workflow.start_by_hand(store, "mechanical", q("400 mm"))
    for name, length, height, z in (("block", 30, 10, 0), ("lid", 30, 3, 10), ("beam", 300, 20, 100)):
        sizes = {"length": mm(length), "width": mm(20), "height": mm(height)}
        _call(
            workspace, store.id, "cad_create_part", part_id=name, name=name, generator="box", parameters=sizes
        )
        place = {"translation": mm(0, 0, z)}
        _call(workspace, store.id, "assembly_add_part", id=name, part_id=name, transform=place)
    _call(
        workspace, store.id, "fasten_parts", id="lid-screws", method="screw_in_plastic",
        instances=["lid", "block"], size="M3", points=[mm(-8, 0, 13), mm(8, 0, 13)], length=mm(10),
    )  # fmt: skip
    _call(workspace, store.id, "print_choose_profiles", printer_id="prusa-mk4s", material_id="pla")
    _call(workspace, store.id, "print_split_part", part_id="beam")
    _call(workspace, store.id, "cad_export")
    copy = workspace.open(copy_project(workspace, store.id).project.id)
    assert _design(copy) == _design(store)
    assert mechanical_design_hash(copy) == mechanical_design_hash(store)
    assert any(p.piece for p in copy.list_parts())
    assert not [p for p in _files(copy.root) if p.endswith((".stl", ".step"))]
    assert not [p.id for p in copy.list_parts() if p.exports.stl or p.exports.step]
    workflow.start_by_hand(copy, "mechanical")
    assert _call(workspace, copy.id, "fasten_check")["failed"] == []


@needs_bwrap
def test_files_that_parts_are_made_from_come_along(workspace: Workspace) -> None:
    store = _by_hand(workspace)
    drawing = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 9 9"><rect width="9" height="6"/></svg>'
    _call(workspace, store.id, "cad_import_file", part_id="sign", name="Sign", drawing=drawing)
    _call(workspace, store.id, "assembly_add_part", id="sign", part_id="sign")
    packed = pack_project(store)
    opened = workspace.open(open_project_file(workspace, packed).project.id)
    assert mechanical_design_hash(opened) == mechanical_design_hash(store)
    workflow.start_by_hand(opened, "mechanical", q("100 mm"))
    _call(workspace, opened.id, "cad_set_dimensions", part_id="sign", values={"width": q("20 mm")})
    assert opened.load_part("sign").bounding_box is not None

    file = store.load_part("sign").file
    assert file is not None
    files = _unzip(packed)
    without = {path: data for path, data in files.items() if path != file}
    extra = {"mechanical/imports/more.svg": b"<svg/>"}
    for bad in (without, {**files, file: b"no drawing"}, {**files, **extra}):
        _refused(workspace, _zip(bad))
    _refused(
        workspace, _changed(packed, "mechanical/parts/sign.json", lambda p: p.update(file="project.json"))
    )


def test_a_project_that_waits_for_an_approval(workspace: Workspace) -> None:
    store = workspace.create("Lamp")
    options = [{"id": i, "title": i} for i in "ab"]
    made = _call(
        workspace, store.id, "proposal_create", title="t", options=options, recommended_option_id="a"
    )
    _call(workspace, store.id, "workflow_request_approval", proposal_id=made["proposal"]["id"])
    project = copy_project(workspace, store.id).project
    assert project.stage is Stage.CONCEPT and project.pending_gate is None and not project.stale_stages
    assert store.load_project().pending_gate is Gate.G1


def test_names_of_copies(workspace: Workspace) -> None:
    store = workspace.create("Lamp")
    assert [copy_project(workspace, store.id).project.name for _ in range(2)] == [
        "Lamp (copy)",
        "Lamp (copy 2)",
    ]
    assert open_project_file(workspace, pack_project(store)).project.name == "Lamp (2)"
    long = workspace.create("x" * 100)
    assert copy_project(workspace, long.id).project.name == "x" * 93 + " (copy)"


def test_a_copy_waits_until_nothing_is_being_written(
    workspace: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _example(workspace, "first-light")
    monkeypatch.setattr(copies, "_WAIT_S", 0.2)
    with workflow.stage_window(store, Stage.INTAKE, "agent"), pytest.raises(Conflict):
        copy_project(workspace, store.id)
    with store.lock("bench"), pytest.raises(Conflict):
        pack_project(store)
    assert len(workspace.list()) == 1

    monkeypatch.setattr(copies, "_WAIT_S", 20.0)
    done = threading.Event()
    failed: list[Exception] = []

    def edit() -> None:
        n = 0
        while not done.is_set():
            n += 1
            try:
                _call(
                    workspace,
                    store.id,
                    "bench_edit",
                    operations=[{"op": "move", "ref": "D1", "x": n, "y": 5}],
                )
            except Exception as exc:
                failed.append(exc)

    writer = threading.Thread(target=edit)
    writer.start()
    try:
        made = [copy_project(workspace, store.id) for _ in range(5)]
    finally:
        done.set()
        writer.join()
    assert not failed
    for m in made:
        assert _call(workspace, m.project.id, "bench_open")["circuit"]["components"]


def test_a_failure_leaves_nothing_behind(workspace: Workspace, monkeypatch: pytest.MonkeyPatch) -> None:
    store = _example(workspace, "first-light")
    before = _files(workspace.root)

    def fail(*args: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(copies, "_events", fail)
    with pytest.raises(OSError):
        copy_project(workspace, store.id)
    assert _files(workspace.root) == before and [p.name for p in workspace.root.iterdir()] == [store.id]


def test_a_link_out_of_the_project_is_not_followed(tmp_path: Path, workspace: Workspace) -> None:
    store = _example(workspace, "first-light")
    secret = tmp_path / "secret.json"
    secret.write_text("{}")
    (store.root / "mechanical" / "print.json").symlink_to(secret)
    with pytest.raises(ValidationFailed, match="link"):
        pack_project(store)


def test_agents_have_no_tool_for_it() -> None:
    texts = [f"{t.name} {t.title}".lower() for t in all_tools()]
    assert not [t for t in texts if "project" in t and ("copy" in t or "file" in t and "export" not in t)]


# --- Untrusted files ------------------------------------------------------------------------------


@pytest.fixture
def packed(workspace: Workspace) -> bytes:
    store = _example(workspace, "sliding-gate")
    return pack_project(store)


def test_files_that_no_project_has_are_refused(workspace: Workspace, packed: bytes) -> None:
    good = _unzip(packed)
    names = [
        "../evil.py", "/etc/evil", "electronics/../../evil", "firmware/../U1/U1.ino", "C:\\evil", "evil/",
        "..", "", "mechanical/parts/../x.py", "mechanical/parts/.x.py", "mechanical/parts/x.sh",
        "firmware/U1/U2.ino", "firmware/U1/U1.ino\n", "FORGE.project.yaml", "forge.project.yaml",
        "decisions.log.jsonl", "events.jsonl", "proposals/p.json", "questions/q.json", ".forge/x.lock",
        "calcs/c/run.json", "electronics/sim/s/run.json", "electronics/board-check.json",
        "mechanical/sim/interference.json", "outputs/x.html",
    ]  # fmt: skip
    for name in names:
        _refused(workspace, _zip({**good, name: b"{}"}), "no project has")


def test_odd_archives_are_refused(workspace: Workspace, packed: bytes) -> None:
    good = _unzip(packed)

    def link(entry: zipfile.ZipInfo) -> None:
        entry.external_attr = 0o120777 << 16

    def bzip(entry: zipfile.ZipInfo) -> None:
        entry.compress_type = zipfile.ZIP_BZIP2

    _refused(workspace, _zip(good, link), "no project has")
    _refused(workspace, _zip(good, bzip), "no project has")
    twice = io.BytesIO()
    with zipfile.ZipFile(twice, "w") as archive, pytest.warns(UserWarning):
        archive.writestr("project.json", good["project.json"])
        archive.writestr("project.json", good["project.json"])
    _refused(workspace, twice.getvalue(), "no project has")
    locked = bytearray(_zip(good))
    locked[locked.rfind(b"PK\1\2") + 8] |= 1
    _refused(workspace, bytes(locked), "no project has")
    for data in (b"", b"hello", packed[:-1], packed[: len(packed) // 2], _zip({}), b"x" * 5000):
        _refused(workspace, data)
    middle = bytearray(packed)
    middle[len(packed) // 2] ^= 0xFF
    _refused(workspace, bytes(middle))
    _refused(workspace, _zip({k: v for k, v in good.items() if k != "project.json"}), "not a Forge project")


def test_bombs_are_refused(workspace: Workspace, packed: bytes, monkeypatch: pytest.MonkeyPatch) -> None:
    good = _unzip(packed)
    _refused(workspace, _zip({**good, "firmware/U9/U9.ino": b" " * 2_000_000}), "packed in a way")
    _refused(workspace, _zip({**good, "firmware/U9/U9.ino": b" " * (copies._MAX_TEXT + 1)}), "too large")
    many = {f"firmware/U{n}/U{n}.ino": b"" for n in range(copies.MAX_FILES + 1)}
    _refused(workspace, _zip({**good, **many}), "too many")
    lying = bytearray(_zip({**good, **many}))  # the end says that there are only a few
    struct.pack_into("<HH", lying, len(lying) - 14, 3, 3)
    _refused(workspace, bytes(lying), "too many|damaged")
    monkeypatch.setattr(copies, "MAX_UNPACKED", 10_000)
    _refused(workspace, packed, "too large")
    monkeypatch.setattr(copies, "MAX_PACKED", 1000)
    _refused(workspace, packed, "too large")


def test_a_forged_file_brings_no_approval(workspace: Workspace, packed: bytes) -> None:
    fakes: list[dict[str, Any]] = [
        {"approved_gates": {"G1": "dec-1"}},
        {"stage": "MECH_DESIGN"},
        {"stage": "AWAITING_APPROVAL"},
        {"pending_gate": "G1"},
        {"id": "sliding-gate"},
        {"decisions": []},
        {"format": 0},
    ]
    for fake in fakes:
        _refused(workspace, _changed(packed, "project.json", lambda raw, f=fake: raw.update(f)), "damaged")
    _refused(workspace, _changed(packed, "project.json", lambda raw: raw.update(format=2)), "newer version")


def test_data_must_be_valid_and_fit_together(workspace: Workspace, packed: bytes) -> None:
    good = _unzip(packed)
    part = next(n for n in good if n.startswith("mechanical/parts/") and n.endswith(".json"))
    part_id = json.loads(good[part])["id"]
    glb = f"mechanical/exports/{part_id}.glb"
    bench = "electronics/bench.json"
    for data in (b"[]", b"{", b'{"a": NaN}', b"[" * 100_000, b"\xff\xfe", b"null"):
        _refused(workspace, _zip({**good, bench: data}), "damaged")
        _refused(workspace, _zip({**good, "project.json": data}), "damaged")
    _refused(workspace, _changed(packed, part, lambda p: p.update(id="other")))
    _refused(workspace, _changed(packed, part, lambda p: p.update(script_path="../../../.bashrc")), "damaged")
    _refused(workspace, _changed(packed, part, lambda p: p.update(generator="os.system")), "newer version")
    _refused(workspace, _zip({**good, "mechanical/parts/ghost.py": SCRIPT.encode()}), "belongs to no part")
    _refused(workspace, _zip({k: v for k, v in good.items() if k != part}), "belongs to no part")
    around = Piece(of=part_id, number=1, count=2, axis="x").model_dump(mode="json")
    _refused(workspace, _changed(packed, part, lambda p: p.update(piece=around)), "damaged")

    def shape(description: dict[str, Any]) -> bytes:
        text = json.dumps(description).encode()
        return struct.pack("<4sIII4s", b"glTF", 2, 20 + len(text), len(text), b"JSON") + text

    spy = shape({"buffers": [{"uri": "https://example.com/spy", "byteLength": 1}]})
    escaped = spy.replace(b'"uri"', b'"\\u0075ri"')
    escaped = struct.pack("<4sIII4s", b"glTF", 2, len(escaped), len(escaped) - 20, b"JSON") + escaped[20:]
    for bad in (spy, escaped, b"", b"glTF", b"<html>" * 10):
        _refused(workspace, _zip({**good, glb: bad}), "damaged")


@needs_bwrap
def test_nothing_runs_when_a_file_is_opened(workspace: Workspace, monkeypatch: pytest.MonkeyPatch) -> None:
    store = _by_hand(workspace)
    data = pack_project(store)
    evil = b"import os\nos.system('touch /tmp/evil')\ndef build(size=20.0):\n    return None\n"
    files = {**_unzip(data), "mechanical/parts/base.py": evil}

    ran: list[str] = []
    isolated = sandbox._run_isolated

    def watched(source: str, *args: Any) -> Any:
        ran.append(source)
        return isolated(source, *args)

    with monkeypatch.context() as m:
        m.setattr(sandbox, "_run_isolated", watched)
        opened = workspace.open(open_project_file(workspace, _zip(files)).project.id)
    own = Path(sandbox.__file__).with_name("_check_shapes.py").read_text()
    assert ran == [own]  # Forge's own look at the shapes, and nothing from the file
    workflow.start_by_hand(opened, "mechanical")
    with pytest.raises(ForgeError) as caught:
        _call(workspace, opened.id, "cad_update_part", part_id="base", parameters={"size": 30.0})
    assert caught.value.code == "SandboxViolation"


def test_text_from_a_file_is_only_text_in_drawings(workspace: Workspace) -> None:
    store = _example(workspace, "first-light")
    _call(workspace, store.id, "breadboard_make")
    evil = '"><img src=x onerror=alert(1)>'

    def poison(raw: Any) -> None:
        for item in [*raw["plan"]["parts"], *raw["plan"]["beside"]]:
            item["name"] = f"red {evil}"
            for key in ("value", "why", "how"):
                if key in item:
                    item[key] = evil
        for step in raw["plan"]["steps"]:
            step["title"], step["text"] = evil, [evil]
        raw["plan"]["notes"] = raw["plan"]["warnings"] = [evil]

    data = _changed(pack_project(store), "electronics/breadboard.json", poison)
    opened = open_project_file(workspace, data).project
    drawing = _call(workspace, opened.id, "breadboard_get", drawing=True)["drawing"]
    assert "&lt;img" in drawing and "<img" not in drawing
    page = _call(workspace, opened.id, "breadboard_print")["path"]
    assert "<img" not in (workspace.open(opened.id).root / page).read_text()
    many = _changed(data, "electronics/breadboard.json", lambda raw: raw["plan"].update(boards=10**9))
    _refused(workspace, many, "damaged")


# --- Own parts ------------------------------------------------------------------------------------


def _blue(workspace: Workspace, volts: float = 3.1) -> str:
    made = _call(
        workspace, None, "parts_save_own", name="Blue LED", like="kingbright-wp7113id",
        params={"forward_voltage": {"value": volts, "unit": "V"}},
        sources=["measured by the user", "https://example.com/led.pdf"],
    )  # fmt: skip
    return made["part"]["id"]


def _with_own(workspace: Workspace) -> ProjectStore:
    """The circuit is also on a breadboard, so its plan has to follow a new id."""
    store = _example(workspace, "first-light")
    module = _call(
        workspace, None, "parts_save_own", name="Echo sensor",
        module={
            "pins": [{"id": "VCC", "kind": "power_in"}, {"id": "TRIG"}, {"id": "GND", "kind": "ground"}],
            "supply_voltage_min": {"value": 4.5, "unit": "V"},
            "supply_voltage_max": {"value": 5.5, "unit": "V"},
            "supply_current": {"value": 15, "unit": "mA"},
            "description": "Hears how far away things are",
        },
    )["part"]["id"]  # fmt: skip
    adding = [{"op": "add", "part_id": p, "x": x, "y": 30} for p, x in ((_blue(workspace), 20), (module, 40))]
    _call(workspace, store.id, "bench_edit", operations=adding)
    _call(workspace, store.id, "breadboard_make")
    return store


def test_own_parts_travel_with_the_file(
    tmp_path: Path, workspace: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _with_own(workspace)
    data, mine = pack_project(store), own_parts()
    there = _elsewhere(tmp_path, monkeypatch)
    assert not own_parts()
    made = open_project_file(there, data)
    assert own_parts() == mine and len(made.notes) == 2
    assert not open_project_file(there, data).notes  # now they are here
    assert own_parts() == mine


def test_an_own_part_with_the_same_name_is_never_changed(
    tmp_path: Path, workspace: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = pack_project(_with_own(workspace))
    there = _elsewhere(tmp_path, monkeypatch)
    old = _blue(there, 2.8)
    kept = own_parts()[old]
    made = open_project_file(there, data)
    assert own_parts()[old] == kept
    assert "with other numbers. It stays as it is" in " ".join(made.notes)
    draft = _call(there, made.project.id, "bench_open")
    used = {c["component_id"] for c in draft["circuit"]["components"]}
    assert old not in used and f"{old}-2" in used
    volts = own_parts()[f"{old}-2"].params["forward_voltage"]
    assert volts == q("3.1 V")
    assert not draft["design_changed"]
    assert not _call(there, made.project.id, "breadboard_get")["stale"]
    count = len(own_parts())
    open_project_file(there, data)  # the second one is found again
    assert len(own_parts()) == count


def test_a_part_that_is_gone_is_named(workspace: Workspace) -> None:
    store = _with_own(workspace)
    data = pack_project(store)
    blue = "kingbright-wp7113id--blue-led"
    remove_own(blue)
    assert blue in copy_project(workspace, store.id).notes[0]
    without = pack_project(store)
    assert blue in open_project_file(workspace, without).notes[0]
    broken = _changed(data, "electronics/bench.json", lambda raw: raw.pop("circuit"))
    _refused(workspace, broken, "damaged")


def test_own_parts_from_a_file_hold_no_model_text(workspace: Workspace) -> None:
    data = pack_project(_with_own(workspace))
    evil = {"spice": {"kind": "model", "name": "X", "text": ".model X D()\n.control\nshell touch /tmp/x"}}
    _refused(
        workspace, _changed(data, "project.json", lambda raw: raw["own_parts"][0].update(evil)), "damaged"
    )


@pytest.mark.skipif(bwrap_path() is None, reason="needs bubblewrap")
def test_a_shape_that_never_ends_is_refused(workspace: Workspace, monkeypatch: pytest.MonkeyPatch) -> None:
    """OpenCascade would calculate forever with this one, and nothing in Forge would answer any more."""
    store = _by_hand(workspace)
    files = _unzip(pack_project(store))
    path = next(p for p in files if p.endswith(".brep"))
    for damaged in (b"", b"no shape", files[path][: len(files[path]) // 2]):
        _refused(workspace, _zip(files | {path: damaged}), "3D part|damaged")
    monkeypatch.setattr("forge_mechanical.imported.SHAPES_S", 0.01)
    _refused(workspace, _zip(files), "can't be opened")


def test_a_file_brings_only_own_parts_that_it_uses(
    tmp_path: Path, workspace: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    files = _unzip(pack_project(_with_own(workspace)))
    info = json.loads(files["project.json"])
    extra = {**info["own_parts"][0], "name": "Nobody asked for this"}
    info["own_parts"].append(extra)
    files["project.json"] = json.dumps(info).encode()
    there = _elsewhere(tmp_path, monkeypatch)
    open_project_file(there, _zip(files))
    assert not any("Nobody" in p.name for p in own_parts().values())
    assert own_parts()
