import json
import shutil
import threading
import zipfile
from pathlib import Path
from typing import Any

import pytest
from forge_core.errors import Conflict, NotFound, ValidationFailed
from forge_core.schemas import Actor, Circuit
from forge_core.store import ProjectStore, Workspace
from forge_core.units import q
from forge_electronics.board_route import route
from forge_electronics.circuit import add_component
from forge_electronics.reference import rail, wire
from forge_mechanical.enclosure import CaseContents, CaseStyle, plan_case
from forge_tools import boards
from forge_tools.cases import listing_problems
from forge_tools.registry import ToolContext, call_tool

KICAD = shutil.which("kicad-cli") is not None


def mm(value: float) -> dict[str, Any]:
    return {"value": value, "unit": "mm"}


@pytest.fixture
def store(tmp_path: Path) -> ProjectStore:
    return Workspace(tmp_path / "projects").create("Board")


def call(store: ProjectStore, name: str, actor: Actor = "agent", **args: Any) -> dict[str, Any]:
    return call_tool(name, args, ToolContext(Workspace(store.root.parent), store.id, actor=actor))


def button_led(circuit: Circuit) -> None:
    add_component(circuit, "meanwell-gst25a05", "PS1")
    add_component(circuit, "pushbutton-generic", "SW1")
    add_component(circuit, "resistor-generic", "R1", q("330 ohm"))
    add_component(circuit, "kingbright-wp7113id", "D1")
    wire(circuit, {"5V": "PS1.V+ SW1.1", "SW": "SW1.2 R1.1", "LED": "R1.2 D1.A", "GND": "D1.K PS1.V-"})
    rail(circuit, "5V", "5 V")


@pytest.fixture
def made(store: ProjectStore) -> ProjectStore:
    with store.edit_circuit() as circuit:
        button_led(circuit)
    call(store, "board_make")
    return store


def test_from_circuit_to_files(made: ProjectStore) -> None:
    stage = made.load_project().stage
    board = call(made, "board_get")
    assert board["exists"] and not board["stale"] and not board["from_draft"]
    assert {p["ref"] for p in board["parts"]} == {"PS1", "SW1", "R1", "D1"}
    assert board["tracks"] is None and board["parts"][0]["shape"] is None
    assert len(board["missing"]) == board["connections"] == 6  # the button has four legs
    assert not board["problems"]
    out = call(made, "board_route")
    assert out["complete"] and not out["missing"] and not out["problems"]
    check = call(made, "board_check")
    rows = {c["id"]: c for c in check["checks"]}
    assert rows["copper"]["status"] == "ok", rows
    if KICAD:
        assert check["ok"], check
    else:
        assert not check["ok"] and rows["drc"]["status"] == "not_checked"
    assert call(made, "board_get")["checks"] == check["checks"]
    printed = call(made, "board_export", kind="print")
    assert printed["files"] == ["copper-bottom.svg", "copper-top-mirrored.svg", "parts-from-above.svg"]
    # It changed nothing that a gate looks at.
    assert made.load_project().stage == stage and made.list_runs() == []


@pytest.mark.skipif(not KICAD, reason="needs kicad-cli")
def test_files_for_a_board_maker(made: ProjectStore) -> None:
    with pytest.raises(ValidationFailed, match="isn't ready") as failed:
        call(made, "board_export", kind="board_maker")
    assert failed.value.details["problems"]
    call(made, "board_route")
    out = call(made, "board_export", kind="board_maker")
    with zipfile.ZipFile(made.resolve(out["path"])) as archive:
        names = archive.namelist()
        ends = (".gtl", ".gbl", ".gts", ".gbs", ".gto", ".gm1")
        assert all(any(n.endswith(end) for n in names) for end in ends)
        assert any("PTH" in n and n.endswith(".drl") for n in names)
        top = archive.read(next(n for n in names if n.endswith(".gtl")))
        assert b"%TF.FileFunction,Copper,L1,Top*%" in top
    everything = call(made, "outputs_export", contents=["circuit", "board"])
    wanted = {"board/gerbers.zip", "board/print/copper-bottom.svg", "circuit/board.kicad_pcb"}
    assert wanted <= set(everything["files"])
    exported = call(made, "kicad_export")
    assert any(f.endswith(".kicad_pcb") for f in exported["files"]) and not exported["notes"]


def test_without_kicad_nothing_passes(made: ProjectStore, monkeypatch: pytest.MonkeyPatch) -> None:
    call(made, "board_route")
    monkeypatch.setattr("forge_electronics.kicad.shutil.which", lambda _: None)
    check = call(made, "board_check")
    assert [c["status"] for c in check["checks"]] == ["ok", "not_checked", "not_checked"]
    assert not check["ok"]
    with pytest.raises(ValidationFailed, match="needs KiCad"):
        call(made, "board_export", kind="board_maker")
    assert call(made, "board_export", kind="print")["files"]


def test_editing(made: ProjectStore) -> None:
    call(made, "board_route")
    before = {p["ref"]: p for p in call(made, "board_get")["parts"]}
    other = call(made, "board_get", drawing=True)
    assert other["tracks"] and other["parts"][0]["shape"]["pads"]
    ops = [
        {"op": "size", "width": mm(60), "height": mm(40)},
        {"op": "move", "ref": "R1", "x": mm(48.26), "y": mm(20)},
        {"op": "turn", "ref": "R1", "rotation": 90},
    ]
    out = call(made, "board_edit", operations=ops)
    part = next(p for p in out["parts"] if p["ref"] == "R1")
    assert (part["x"], part["y"], part["rotation"], part["fixed"]) == (48.26, 20, 90, True)
    assert {m["net"] for m in out["missing"]} >= {"SW", "LED"}
    assert out["width"]["value"] == 60
    # Holes in the corners follow the size.
    assert max(h["x"] for h in out["holes"]) == 55.5
    arranged = call(made, "board_arrange")
    assert next(p for p in arranged["parts"] if p["ref"] == "R1") == part
    assert before["R1"]["fixed"] is False
    # Problems have names, and the router refuses to begin.
    out = call(made, "board_edit", operations=[{"op": "move", "ref": "D1", "x": mm(48.26), "y": mm(20)}])
    assert any(set(p["refs"]) == {"D1", "R1"} for p in out["problems"])
    with pytest.raises(ValidationFailed, match="don't fit"):
        call(made, "board_route")
    for bad in (
        {"op": "move", "ref": "D1", "x": mm(500), "y": mm(0)},
        {"op": "footprint", "ref": "R1", "footprint": "dip-16"},
        {"op": "size", "width": mm(5), "height": mm(5)},
    ):
        with pytest.raises(ValidationFailed):
            call(made, "board_edit", operations=[bad])
    with pytest.raises(NotFound):
        call(made, "board_edit", operations=[{"op": "turn", "ref": "R9", "rotation": 0}])


def test_a_moved_part_pushes_other_tracks_away(made: ProjectStore) -> None:
    """A part on top of a track of another net must not leave a short behind."""
    call(made, "board_route")
    board = boards.load_board(made)
    assert board
    track = next(t for t in board.tracks if t.net == "5V")
    x, y = track.points[0]
    operations = [{"op": "move", "ref": "R1", "x": mm(x), "y": mm(y)}]
    call(made, "board_edit", operations=operations)
    board = boards.load_board(made)
    assert board
    copper = boards._copper(board)
    drawn = {t.net for t in board.tracks}
    assert not any(set(s.split(" and ")) & drawn for s in copper.shorts)


def test_stale_and_kept(made: ProjectStore) -> None:
    call(made, "board_route")
    old = {p["ref"]: (p["x"], p["y"]) for p in call(made, "board_get")["parts"]}
    with made.edit_circuit() as circuit:
        add_component(circuit, "capacitor-ceramic-generic", "C1", q("100 nF"))
        wire(circuit, {"5V": "C1.1", "GND": "C1.2"})
    stale = call(made, "board_get")
    assert stale["stale"] and any("C1" in c for c in stale["changes"])
    assert "The board isn't in the KiCad project" in call(made, "kicad_export")["notes"][0]
    new = call(made, "board_make")
    assert not new["stale"]
    assert {r: at for r, at in ((p["ref"], (p["x"], p["y"])) for p in new["parts"]) if r != "C1"} == old
    # Wires that stayed the same keep their tracks.
    kept = {t.net for t in boards.load_board(made).tracks}  # type: ignore[union-attr]
    assert kept == {"SW", "LED"}
    out = call(made, "board_route", only_missing=True)
    assert out["complete"], out


def test_unknown_parts_are_named(store: ProjectStore) -> None:
    with store.edit_circuit() as circuit:
        button_led(circuit)
        add_component(circuit, "gct-usb4085", "J1")
        wire(circuit, {"5V": "J1.VBUS", "GND": "J1.GND"})
    out = call(store, "board_make")
    assert [m["ref"] for m in out["without_footprint"]] == ["J1"]
    assert any("J1 (USB-C receptacle" in p["text"] for p in out["problems"])
    with pytest.raises(ValidationFailed) as failed:
        call(store, "board_route")
    assert "J1" in failed.value.details["problems"][0]
    leave = {"op": "leave_out", "ref": "J1", "reason": "soldered to wires"}
    out = call(store, "board_edit", operations=[leave])
    assert not out["without_footprint"] and out["left_out"] == {"J1": "soldered to wires"}
    out = call(store, "board_edit", operations=[{"op": "put_on", "ref": "J1"}])
    assert next(p for p in out["parts"] if p["ref"] == "J1")["footprint"] == "terminal-6"


def test_dangerous_voltage_is_refused(store: ProjectStore) -> None:
    with pytest.raises(ValidationFailed, match="no circuit"):
        call(store, "board_make")
    with store.edit_circuit() as circuit:
        button_led(circuit)
        rail(circuit, "5V", "230 V")
    with pytest.raises(ValidationFailed, match="60 V"):
        call(store, "board_make")
    with pytest.raises(NotFound, match="no board"):
        call(store, "board_route")


def test_current_sets_the_width(made: ProjectStore) -> None:
    more = {"op": "current", "net": "LED", "current": {"value": 3, "unit": "A"}}
    out = call(made, "board_edit", operations=[more])
    net = next(n for n in out["nets"] if n["name"] == "LED")
    assert net["set_by_hand"] and net["width"]["value"] == pytest.approx(1.4)
    out = call(made, "board_edit", operations=[{"op": "current", "net": "LED", "current": None}])
    assert not next(n for n in out["nets"] if n["name"] == "LED")["set_by_hand"]


def test_follows_the_draft(store: ProjectStore) -> None:
    with store.edit_circuit() as circuit:
        button_led(circuit)
    call(store, "bench_open")
    call(store, "bench_edit", operations=[{"op": "add", "part_id": "resistor-generic", "x": 1, "y": 1}])
    out = call(store, "board_make")
    assert out["from_draft"] and "R2" in {p["ref"] for p in out["parts"]}
    assert "R2" not in {c.ref for c in store.load_circuit().components}


def test_stop_and_cancel(made: ProjectStore) -> None:
    before = boards._path(made).read_text()
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(Exception, match="cancelled"):
        call_tool("board_route", {}, ToolContext(Workspace(made.root.parent), made.id, cancel=cancel))
    assert boards._path(made).read_text() == before
    real = route

    def stopping(board: Any, **options: Any) -> Any:
        call(made, "board_stop")
        return real(board, **options)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("forge_tools.boards.route", stopping)
        out = call(made, "board_route")
    assert out["stopped"] == "it was stopped"
    assert call(made, "board_route")["stopped"] == ""  # an old request doesn't count

    def changing(board: Any, **options: Any) -> Any:
        call(made, "board_edit", operations=[{"op": "size", "width": mm(80), "height": mm(60)}])
        return real(board, **options)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("forge_tools.boards.route", changing)
        with pytest.raises(Conflict):
            call(made, "board_route")


def test_a_case_for_the_board(made: ProjectStore) -> None:
    ask = call(made, "board_describe_case")
    assert ask["board"] is None and set(ask["needs_height"]) == {"PS1", "SW1", "D1"}
    heights = [{"ref": r, "height": mm(h)} for r, h in (("PS1", 14), ("SW1", 5), ("D1", 9))]
    case = call(made, "board_describe_case", heights=heights)["board"]
    assert len(case["holes"]) == 4 and case["size_x"]["value"] == 40
    items = {i["name"]: i for i in case["items"]}
    assert items["sw1"]["opening"] == "top" and items["ps1"]["opening"] in ("left", "right", "front", "back")
    side, axis = items["ps1"]["opening"], "x" if items["ps1"]["opening"] in ("left", "right") else "y"
    assert (items["ps1"][axis]["value"] > 0) == (side in ("right", "back"))
    # case_create can work with it as it is.
    contents = CaseContents.model_validate({"boards": [case]})
    assert listing_problems(made, contents)[0] == []
    plan = plan_case(contents, CaseStyle())
    assert plan.outside_size[0] > 40 and len(plan.scripts) == 3


def test_calls_that_repeat_are_not_logged(made: ProjectStore) -> None:
    before = len(list(made.events.read()))
    call(made, "board_get")
    call(made, "board_edit", actor="user", operations=[{"op": "ground_pour", "on": False}])
    assert len(list(made.events.read())) == before
    assert json.loads(boards._path(made).read_text())["ground_pour"] is False
