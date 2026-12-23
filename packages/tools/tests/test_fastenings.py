"""Joining a lid to a block, from the tool to the evidence for the final approval."""

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from forge_core import workflow
from forge_core.errors import Conflict, ValidationFailed
from forge_core.schemas import Gate, Part, Stage
from forge_core.store import ProjectStore, Workspace
from forge_tools import ToolContext, call_tool
from forge_tools.mechanical import mechanical_design_hash, part_data

Call = Callable[..., dict[str, Any]]


def mm(value: float) -> dict[str, Any]:
    return {"value": value, "unit": "mm"}


def at(*xyz: float) -> dict[str, Any]:
    return {"value": list(xyz), "unit": "mm"}


SCREWS = {
    "id": "lid-screws", "method": "screw_in_plastic", "instances": ["lid", "block"], "size": "M3",
    "points": [at(-8, 0, 13), at(8, 0, 13)],
}  # fmt: skip


@pytest.fixture
def store(tmp_path: Path) -> ProjectStore:
    return Workspace(tmp_path / "projects").create("Box")


@pytest.fixture
def call(store: ProjectStore) -> Call:
    def run(name: str, /, **args: Any) -> dict[str, Any]:
        return call_tool(name, args, ToolContext(Workspace(store.root.parent), store.id, actor="agent"))

    return run


def ask(call: Call, **proposal: Any) -> str:
    options = [{"id": "a", "title": "One"}, {"id": "b", "title": "Two"}]
    made = call("proposal_create", title="T", options=options, recommended_option_id="a", **proposal)
    call("workflow_request_approval", proposal_id=made["proposal"]["id"])
    return made["proposal"]["id"]


@pytest.fixture
def box(store: ProjectStore, call: Call) -> ProjectStore:
    need = {"id": "R1", "text": "At most 20 mm high", "category": "constraint", "tags": ["geometry"],
            "comparator": "le", "target": mm(20)}  # fmt: skip
    call("requirements_set", requirements=[need])
    workflow.decide(store, Gate.G1, "approve", ask(call, kind="mechanical"))
    for name, height, z in (("block", 10, 0), ("lid", 3, 10)):
        sizes = {"length": mm(30), "width": mm(20), "height": mm(height)}
        call("cad_create_part", part_id=name, name=name, generator="box", parameters=sizes, material="pla")
        call("assembly_add_part", id=name, part_id=name, transform={"translation": at(0, 0, z)})
    return store


def volume(store: ProjectStore, name: str) -> float:
    part = store.load_part(name)
    assert part.mass is not None
    return part.mass.m_as("g") / 1.24e-3


def test_joining_to_the_final_approval(box: ProjectStore, call: Call) -> None:
    before = mechanical_design_hash(box)
    with pytest.raises(ValidationFailed) as error:
        call("fasten_parts", **SCREWS, length=mm(6))
    assert "9.0 to 12.5 mm fits here" in " ".join(error.value.details["problems"])
    assert mechanical_design_hash(box) == before  # nothing was changed

    added = call("fasten_parts", **SCREWS, length=mm(10))["added"]
    assert added == ["lid-screws-screw-1", "lid-screws-screw-2"]
    assert volume(box, "lid") == pytest.approx(30 * 20 * 3 - 2 * 3.1416 * 1.7**2 * 3, abs=0.5)
    assert volume(box, "block") == pytest.approx(30 * 20 * 10 - 2 * 3.1416 * 1.2**2 * 7.5, abs=0.5)
    with pytest.raises(Conflict, match="exists already"):
        call("fasten_parts", **SCREWS, length=mm(10))

    assert call("assembly_check_interference", sweep_steps=19)["report"]["ok"]
    height = [{"requirement_id": "R1", "measure": {"kind": "size", "axis": "z"}}]
    size = call("cad_check_requirements", measurements=height)["run"]["id"]
    with pytest.raises(ValidationFailed) as error:
        ask(call, evidence_run_ids=[size])
    assert "fasten_check" in " ".join(error.value.details["problems"])
    checked = call("fasten_check")
    assert checked["failed"] == []
    workflow.decide(box, Gate.G4, "approve", ask(call, evidence_run_ids=[size, checked["run"]["id"]]))
    assert box.load_project().stage is Stage.OUTPUTS
    files = call("outputs_export", contents=["print", "parts_list"])["files"]
    assert {Path(f).name for f in files if f.endswith(".stl")} == {"block.stl", "lid.stl"}


def test_a_later_change_is_noticed_and_a_joint_can_be_undone(box: ProjectStore, call: Call) -> None:
    whole = volume(box, "block")
    call("fasten_parts", **SCREWS, length=mm(10))
    call("cad_update_part", part_id="block", parameters={"width": mm(5)})
    assert len(box.load_part("block").holes) == 2  # a rebuilt part keeps its holes
    assert "enough material" in " ".join(call("fasten_check")["failed"])
    call("cad_update_part", part_id="block", parameters={"width": mm(20)})
    assert call("fasten_check")["failed"] == []
    call("assembly_remove", kind="instance", id="lid-screws-screw-1")
    assert "every screw or rivet is there" in " ".join(call("fasten_check")["failed"])

    call("fasten_remove", id="lid-screws")
    assert volume(box, "block") == pytest.approx(whole)
    assembly = box.load_assembly()
    assert [i.id for i in assembly.instances] == ["block", "lid"] and assembly.joints == []
    call("fasten_parts", **SCREWS, length=mm(12))  # the same id can be used again


def test_one_part_in_two_places_gets_no_holes(box: ProjectStore, call: Call) -> None:
    call("assembly_add_part", id="spare", part_id="lid", transform={"translation": at(0, 60, 0)})
    with pytest.raises(ValidationFailed, match="more than once"):
        call("fasten_parts", **SCREWS, length=mm(10))


def test_parts_without_holes_keep_their_old_hash(store: ProjectStore) -> None:
    assert "holes" not in part_data(store, Part(id="a", name="A"))
