"""Joining a lid to a block, from the tool to the evidence for the final approval."""

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from forge_core import workflow
from forge_core.errors import Conflict, ValidationFailed
from forge_core.schemas import Gate, Part, Stage, content_hash
from forge_core.store import ProjectStore, Workspace
from forge_mechanical.fastening import Fastening
from forge_tools import ToolContext, call_tool
from forge_tools.fastenings import _joints_hash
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


# --- Snap-fits ------------------------------------------------------------------------------------

TRAY = """from build123d import Box, Pos

def build(width=40.0, height=20.0, wall=2.4):
    inside = Pos(0, 0, wall) * Box(width - 2 * wall, 30 - 2 * wall, height)
    return Pos(0, 0, height / 2) * (Box(width, 30, height) - inside)
"""
SNAPS = {"id": "hooks", "method": "snap_fit", "instances": ["cover", "tray"],
         "points": [at(16, 0, 20), at(-16, 0, 20)]}  # fmt: skip


def hooks(length: float = 12, **more: Any) -> dict[str, Any]:
    sizes = {"toward": [[1, 0, 0], [-1, 0, 0]], "arm_length": mm(length), "arm_thickness": mm(1.2)}
    return {"snap": sizes | more}


@pytest.fixture
def tray(store: ProjectStore, call: Call, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> ProjectStore:
    monkeypatch.setenv("FORGE_CONFIG_DIR", str(tmp_path / "config"))
    need = {"id": "R1", "text": "At most 30 mm high", "category": "constraint", "tags": ["geometry"],
            "comparator": "le", "target": mm(30)}  # fmt: skip
    call("requirements_set", requirements=[need])
    workflow.decide(store, Gate.G1, "approve", ask(call, kind="mechanical"))
    size = {"width": mm(40), "height": mm(20), "wall": mm(2.4)}
    call("cad_create_part", part_id="tray", name="Tray", script=TRAY, parameters=size, material="pla")
    size = {"length": mm(40), "width": mm(30), "height": mm(2)}
    call("cad_create_part", part_id="cover", name="Cover", generator="box", parameters=size, material="pla")
    call("assembly_add_part", id="tray", part_id="tray", transform={"translation": at(0, 0, 0)})
    call("assembly_add_part", id="cover", part_id="cover", transform={"translation": at(0, 0, 20)})
    return store


def test_a_snap_fit_is_made_checked_and_undone(tray: ProjectStore, call: Call) -> None:
    before, whole = mechanical_design_hash(tray), (volume(tray, "tray"), volume(tray, "cover"))
    with pytest.raises(ValidationFailed) as error:
        call("fasten_parts", **SNAPS, **hooks(8))
    assert "needs an arm of at least 10.9 mm" in " ".join(error.value.details["problems"])
    assert mechanical_design_hash(tray) == before

    made = call("fasten_parts", **SNAPS, **hooks())
    said = " ".join(made["not_checked"])
    assert made["added"] == [] and "force" in said and "stand up" in said
    assert volume(tray, "tray") < whole[0] and volume(tray, "cover") > whole[1]
    assert call("assembly_check_interference")["report"]["ok"]
    checked = call("fasten_check")
    assert checked["failed"] == []
    assert any("Prusament" in a or "prusament" in a for a in checked["run"]["assumptions"])
    spot = call("cad_describe_point", part_id="cover", point=at(17.1, 0, -5))["spot"]
    assert spot["joint"] == "hooks"

    call("fasten_remove", id="hooks")
    assert (volume(tray, "tray"), volume(tray, "cover")) == pytest.approx(whole)
    assert mechanical_design_hash(tray) == before


def test_hooks_follow_a_change_of_the_parts(tray: ProjectStore, call: Call) -> None:
    call("fasten_parts", **SNAPS, **hooks())
    call("cad_update_part", part_id="cover", parameters={"height": mm(3)})  # a rebuild keeps them
    assert call("fasten_check")["failed"] == []

    # Wider, with a thicker wall: the slots move at once, and the hooks with them.
    call("cad_update_part", part_id="tray", parameters={"width": mm(50), "wall": mm(3)})
    call("cad_update_part", part_id="cover", parameters={"length": mm(50)})
    assert call("fasten_check")["failed"] == []
    box = tray.load_part("cover").bounding_box
    assert box is not None and box.max.value[0] == pytest.approx(25)
    assert len(tray.load_part("cover").snaps) == len(tray.load_part("tray").snaps) == 2

    # Higher: the lid is inside the tray until somebody moves it.
    call("cad_update_part", part_id="tray", parameters={"height": mm(25)})
    assert call("fasten_check")["failed"]
    call("assembly_move_part", instance_id="cover", transform={"translation": at(0, 0, 25)})
    assert call("fasten_check")["failed"] == []
    assert call("assembly_check_interference")["report"]["ok"]
    slot = tray.load_part("tray").snaps[0].outline[0].value
    assert slot[2] == pytest.approx(25 - 12 + 0.2, abs=0.001)

    # The whole box is turned over and moved, one part after the other.
    over = [0.0, 1.0, 0.0, 0.0]
    for name, z in (("tray", 60), ("cover", 35)):
        call("assembly_move_part", instance_id=name, transform={"translation": at(9, 0, z), "rotation": over})
    assert call("fasten_check")["failed"] == []
    for name, z in (("tray", 0), ("cover", 25)):
        call("assembly_move_part", instance_id=name, transform={"translation": at(0, 0, z)})
    assert call("fasten_check")["failed"] == []

    # Too low for the arms.
    call("cad_update_part", part_id="tray", parameters={"height": mm(13)})
    call("assembly_move_part", instance_id="cover", transform={"translation": at(0, 0, 13)})
    assert "no flat wall" in " ".join(call("fasten_check")["failed"])
    call("fasten_remove", id="hooks")
    assert tray.load_part("cover").snaps == [] and tray.load_part("tray").snaps == []


def test_the_print_material_decides_how_far_hooks_bend(tray: ProjectStore, call: Call) -> None:
    call("print_choose_profiles", material_id="petg")
    call("fasten_parts", **SNAPS, **hooks(9))  # too short for PLA
    good = call("fasten_check")
    assert good["failed"] == []
    height = [{"requirement_id": "R1", "measure": {"kind": "size", "axis": "z"}}]
    runs = [call("cad_check_requirements", measurements=height)["run"]["id"], good["run"]["id"]]
    call("assembly_check_interference")

    call("print_choose_profiles", material_id="pla")
    with pytest.raises(ValidationFailed) as error:  # the check was for PETG
        ask(call, evidence_run_ids=runs)
    assert "fasten_check" in " ".join(error.value.details["problems"])
    assert "PLA may stretch 1.22 %" in " ".join(call("fasten_check")["failed"])

    call("print_choose_profiles", material_id="tpu")
    unknown = call("fasten_check")
    assert not any("stretch" in c["name"] for c in unknown["run"]["checks"])
    assert any("TPU 95A may stretch isn't known" in a for a in unknown["run"]["assumptions"])


def test_parts_without_snaps_keep_their_old_hash(store: ProjectStore) -> None:
    glue = {"id": "g", "method": "glue", "instances": ["a", "b"], "points": [], "direction": [0.0, 0.0, -1.0],
            "size": None, "length": None, "insert": None, "rivet": None}  # fmt: skip
    assert _joints_hash(store, [Fastening.model_validate(glue)]) == content_hash([glue])
    assert "snaps" not in part_data(store, Part(id="a", name="A"))
