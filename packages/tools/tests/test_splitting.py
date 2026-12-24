"""A part that is too large for the printer: split it, change it, and put it back together."""

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from forge_core import workflow
from forge_core.errors import Conflict, ValidationFailed
from forge_core.schemas import Gate
from forge_core.store import ProjectStore, Workspace
from forge_core.units import q
from forge_tools import ToolContext, call_tool
from forge_tools.mechanical import mechanical_design_hash, part_shape

Call = Callable[..., dict[str, Any]]


def mm(value: float) -> dict[str, Any]:
    return {"value": value, "unit": "mm"}


def at(*xyz: float) -> dict[str, Any]:
    return {"value": list(xyz), "unit": "mm"}


@pytest.fixture
def store(tmp_path: Path) -> ProjectStore:
    return Workspace(tmp_path / "projects").create("Long")


@pytest.fixture
def call(store: ProjectStore) -> Call:
    """A 300 mm bar that is used twice, once turned, on a printer of 200 mm."""

    def run(name: str, /, **args: Any) -> dict[str, Any]:
        return call_tool(name, args, ToolContext(Workspace(store.root.parent), store.id, actor="agent"))

    need = {"id": "R1", "text": "At most 400 mm long", "category": "constraint", "tags": ["geometry"],
            "comparator": "le", "target": mm(400)}  # fmt: skip
    run("requirements_set", requirements=[need])
    options = [{"id": "a", "title": "One"}, {"id": "b", "title": "Two"}]
    made = run("proposal_create", title="T", options=options, recommended_option_id="a", kind="mechanical")
    run("workflow_request_approval", proposal_id=made["proposal"]["id"])
    workflow.decide(store, Gate.G1, "approve", made["proposal"]["id"], "a")
    run("cad_create_part", part_id="bar", name="Bar", generator="box", material="pla",
        parameters={"length": mm(300), "width": mm(40), "height": mm(20)})  # fmt: skip
    turned = {"translation": at(0, 200, 50), "rotation": [0.70710678, 0, 0, 0.70710678]}
    run("assembly_add_part", id="low", part_id="bar")
    run("assembly_add_part", id="high", part_id="bar", transform=turned)
    return run


@pytest.fixture
def printer(call: Call, store: ProjectStore) -> None:
    profiles = {
        "printer": {"id": "p", "name": "P", "bed_x": mm(200), "bed_y": mm(200), "height": mm(200),
                    "nozzle": mm(0.4), "layer_height": mm(0.2), "sources": ["test"]},
        "material": {"id": "m", "name": "M", "material": "pla", "min_wall": mm(1.2), "clearance": mm(0.4),
                     "density": {"value": 1.24, "unit": "g/cm^3"},
                     "max_overhang": {"value": 45, "unit": "deg"}, "sources": ["test"]},
    }  # fmt: skip
    for kind, profile in profiles.items():
        call("print_save_profile", **{kind: profile})
    call("print_choose_profiles", printer_id="p", material_id="m")


def names(call: Call) -> list[str]:
    return [p["part_id"] for p in call("print_check_parts")["parts"]]


def volume(store: ProjectStore, *parts: str) -> float:
    return sum(s.volume for p in parts for s in part_shape(store, p).solids())


def test_split_change_and_put_back(store: ProjectStore, call: Call, printer: None) -> None:
    start = store.load_assembly()
    plan = call("print_plan_split", part_id="bar")
    assert plan["axis"] == "x" and [p["fits"] for p in plan["pieces"]] == [True, True]
    assert "2 pieces along X" in plan["text"] and "2 pins of 5 x 23 mm line them up" in plan["text"]
    assert store.load_assembly() == start and plan["locked"] is None

    out = call("print_split_part", part_id="bar")
    assert out["pieces"] == ["bar-piece-1", "bar-piece-2"] and out["pin"] == "bar-pin"
    assembly = store.load_assembly()
    assert {i.id: i.part_id for i in assembly.instances}["low"] == "bar-piece-1"
    assert len(assembly.instances) == 2 * (2 + 2)
    assert names(call) == ["bar-piece-1", "bar-piece-2", "bar-pin"]  # nobody has to print the whole
    checked = {p["part_id"]: p for p in call("print_check_parts")["parts"]}
    assert checked["bar-piece-1"]["checks"][0]["status"] == "ok" and checked["bar-pin"]["make"] == "buy"
    assert (checked["bar-piece-2"]["piece_of"], checked["bar-piece-2"]["quantity"]) == ("Bar", 2)
    holes = 4 * 3.14159 / 4 * 5.4**2 * 12
    assert volume(store, *out["pieces"]) == pytest.approx(300 * 40 * 20 - holes, rel=1e-4)
    assert call("assembly_check_interference")["report"]["ok"]
    joints = call("fasten_check")
    assert joints["failed"] == [] and len(joints["run"]["checks"]) == 2

    # Its dimensions are those of the whole, and all pieces follow.
    before = mechanical_design_hash(store)
    sizes = call("cad_get_dimensions", part_id="bar-piece-2")
    assert sizes["used"] == 2 and "whole Bar" in sizes["notes"][0]
    call("cad_set_dimensions", part_id="bar-piece-2", values={"length": mm(360), "height": mm(10)})
    assert mechanical_design_hash(store) != before
    piece = store.load_part("bar-piece-1").bounding_box
    assert piece and piece.max.m_as("mm")[0] - piece.min.m_as("mm")[0] == pytest.approx(180)
    assert call("assembly_check_interference")["report"]["ok"]
    assert call("fasten_check")["failed"] == []
    with pytest.raises(ValidationFailed, match="isn't room for"):  # the pins would no longer fit
        call("cad_set_dimensions", part_id="bar", values={"height": mm(4)})
    assert store.load_part("bar").parameters["height"].m_as("mm") == 10  # type: ignore[union-attr]

    call("print_join_part", part_id="bar-piece-1")
    assert store.load_assembly() == start
    assert names(call) == ["bar"]
    assert len(call("print_split_part", part_id="bar")["pieces"]) == 2  # and once more


def test_pieces_can_be_split_again(store: ProjectStore, call: Call, printer: None) -> None:
    call("cad_create_part", part_id="plate", name="Plate", generator="box", material="pla",
         parameters={"length": mm(300), "width": mm(300), "height": mm(12)})  # fmt: skip
    call("assembly_add_part", id="plate", part_id="plate", transform={"translation": at(0, 0, 200)})
    plan = call("print_plan_split", part_id="plate")
    assert "still too large" in plan["text"]
    call("print_split_part", part_id="plate")
    for part_id in ("plate-piece-1", "plate-piece-2"):
        call("print_split_part", part_id=part_id)
    pieces = [n for n in names(call) if n.startswith("plate") and "pin" not in n]
    assert len(pieces) == 4
    beds = [p["checks"][0]["status"] for p in call("print_check_parts", part_ids=pieces)["parts"]]
    assert beds == ["ok"] * 4
    assert call("fasten_check")["failed"] == []
    assert call("assembly_check_interference", sweep_steps=1)["report"]["ok"]
    call("cad_set_dimensions", part_id="plate", values={"width": mm(320)})
    assert call("fasten_check")["failed"] == []
    assert call("assembly_check_interference", sweep_steps=1)["report"]["ok"]
    with pytest.raises(Conflict, match="split again"):
        call("print_join_part", part_id="plate")
    for part_id in ("plate-piece-1", "plate-piece-2", "plate"):
        call("print_join_part", part_id=part_id)
    assert [i.id for i in store.load_assembly().instances] == ["low", "high", "plate"]


def test_own_cuts_and_refusals(store: ProjectStore, call: Call, printer: None) -> None:
    given = call("print_plan_split", part_id="bar", axis="x", cuts=[mm(-60), mm(70)], pin_diameter=mm(3))
    assert [c["at"]["value"] for c in given["cuts"]] == [-60, 70] and given["pin_diameter"]["value"] == 3
    glue = call("print_plan_split", part_id="bar", pin_diameter=mm(0))
    assert glue["pin_diameter"] is None
    with pytest.raises(ValidationFailed, match="give the axis"):
        call("print_plan_split", part_id="bar", cuts=[mm(0)])
    call("print_split_part", part_id="bar")
    for name, args, why in (
        ("print_split_part", {"part_id": "bar-pin"}, "bought"),
        ("print_split_part", {"part_id": "bar"}, "split already"),
        ("cad_update_part", {"part_id": "bar-piece-1", "material": "petg"}, "its pieces follow"),
        ("fasten_remove", {"id": "low-split"}, "print_join_part"),
    ):
        with pytest.raises((ValidationFailed, Conflict), match=why):
            call(name, **args)
    load = {"id": "w", "kind": "payload", "instance_id": "low-piece-2",
            "magnitude": {"value": 100, "unit": "g"}}  # fmt: skip
    call("assembly_set_load", **load)
    with pytest.raises(ValidationFailed, match="w hold on to a piece"):
        call("print_join_part", part_id="bar")


def test_needs_a_printer(call: Call) -> None:
    with pytest.raises(ValidationFailed, match="choose a printer and a material first"):
        call("print_plan_split", part_id="bar")


def test_a_refused_size_changes_nothing_behind_it(store: ProjectStore, call: Call, printer: None) -> None:
    """The bar is part of a combined one, and that is split. The refusal comes before anything is saved."""
    call("assembly_remove", kind="instance", id="high")
    call("cad_create_part", part_id="knob", name="Knob", generator="cylinder",
         parameters={"diameter": mm(10), "height": mm(20)})  # fmt: skip
    call("assembly_add_part", id="knob", part_id="knob", transform={"translation": at(20, 0, 15)})
    call("cad_combine_parts", first="low", second="knob", way="join")
    pieces = call("print_split_part", part_id="bar-joined")["pieces"]
    call("cad_set_dimensions", part_id="bar", values={"length": mm(320)})
    before = {p: volume(store, p) for p in ["bar", "bar-joined", *pieces]}
    with pytest.raises((Conflict, ValidationFailed)):
        call("cad_set_dimensions", part_id="bar", values={"length": mm(25)})
    assert {p: volume(store, p) for p in before} == before
    assert store.load_part("bar").parameters["length"] == q("320 mm")


def test_rounded_edges_of_a_piece_stay(store: ProjectStore, call: Call, printer: None) -> None:
    first = call("print_split_part", part_id="bar")["pieces"][0]
    call("cad_work_edges", part_id=first, edges=[{"kind": "round", "which": "top", "size": mm(3)}])
    call("cad_set_dimensions", part_id="bar", values={"length": mm(301)})
    assert len(store.load_part(first).edges) == 1
    before = volume(store, "bar", first)
    with pytest.raises((Conflict, ValidationFailed)):  # 3 mm don't fit any more
        call("cad_set_dimensions", part_id="bar", values={"width": mm(5)})
    assert volume(store, "bar", first) == before
