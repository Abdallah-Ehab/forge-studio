import csv
import io
import json
import struct
import zipfile

import design
import pytest
from forge_core.errors import GateLocked, NotFound, SandboxViolation, ValidationFailed
from forge_core.schemas import Part
from forge_core.units import Quantity
from forge_tools import ToolContext, call_tool
from forge_tools.mechanical import mechanical_design_hash
from PIL import Image


def test_pan_tilt_is_built_through_tools(pan_tilt):
    call, store = pan_tilt
    info = call("assembly_get")
    assert len(info["assembly"]["instances"]) == len(design.INSTANCES)
    assert 1000 < Quantity(**info["mass"]["mass"]).m_as("g") < 1400

    result = call("assembly_check_interference", sweep_steps=5)["report"]
    assert result["interferences"] == []
    assert result["ok"]
    assert result["poses_checked"] == 9  # home, and 4 other poses for each of two joints
    assert result["pairs_checked"] > 10

    out = call("cad_render_views")
    assert [i["caption"].split(", ")[1] for i in out["images"]] == [
        "iso view",
        "front view",
        "top view",
        "section view",
    ]
    for image in out["images"]:
        assert Image.open(store.resolve(image["path"])).size == (900, 700)
    assert {b["id"] for b in out["bodies"]} == {i[0] for i in design.INSTANCES}

    files = call("cad_export", formats=["step", "stl", "glb"], assembly_glb=True)["files"]
    assert len(files) == 3 * len(design.PART_CALLS) + 1
    raw = store.resolve(files[-1]).read_bytes()
    doc = json.loads(raw[20 : 20 + struct.unpack("<I", raw[12:16])[0]])
    assert {(n["extras"]["instance_id"], n["extras"]["part_id"]) for n in doc["nodes"]} == {
        (i[0], i[1]) for i in design.INSTANCES
    }

    # A yoke that is too narrow for the cradle must be caught.
    before = mechanical_design_hash(store)
    call("cad_update_part", part_id="yoke", parameters={"inner_width": design.mm(68)})
    assert mechanical_design_hash(store) != before
    clash = call("assembly_check_interference", sweep_steps=1)["report"]
    assert not clash["ok"]
    assert {"cradle", "yoke"} in [{i["a"], i["b"]} for i in clash["interferences"]]

    kinds = [e.type for e in store.events.read()]
    assert kinds.count("cad.part_created") == len(design.PART_CALLS)
    assert kinds.count("cad.part_updated") == 1
    assert "assembly.changed" in kinds


def test_export_for_the_user(pan_tilt):
    call, store = pan_tilt
    before = mechanical_design_hash(store)
    out = call("outputs_export")
    assert out["path"] == f"outputs/{store.id}-files.zip"
    with zipfile.ZipFile(store.resolve(out["path"])) as archive:
        assert archive.testzip() is None and sorted(archive.namelist()) == out["files"]
        content = {name: archive.read(name) for name in archive.namelist()}
    printed = {name for name in content if name.startswith("print/")}
    assert {"print/yoke.stl", "print/cradle.stl"} <= printed
    assert not any("motor" in name or "servo" in name for name in printed)  # bought parts aren't printed
    assert len(content["print/yoke.stl"]) > 1000
    assert sum(name.endswith(".step") for name in content) == len(design.PART_CALLS)
    assert content["cad/assembly.glb"][:4] == b"glTF"
    rows = {
        r["Used as"]: r for r in csv.DictReader(io.StringIO(content["parts_list.csv"].decode("utf-8-sig")))
    }
    assert rows["yoke"]["Get it by"] == "3D printing" and rows["yoke"]["Quantity"] == "1"
    assert "There is no circuit yet." in out["notes"]
    assert mechanical_design_hash(store) == before


def test_export_says_when_there_is_nothing(call):
    with pytest.raises(ValidationFailed, match="nothing to export"):
        call("outputs_export")
    with pytest.raises(ValidationFailed):
        call("outputs_export", contents=[])


def test_part_tools(call, store):
    made = call("cad_create_part", part_id="p", name="P", generator="plate", mass=design.grams(10))
    part = Part.model_validate(made["part"])
    assert part.mass and part.mass.m_as("g") == pytest.approx(10)
    assert part.exports.glb and store.resolve(part.exports.glb).exists()
    with pytest.raises(ValidationFailed, match="already exists"):
        call("cad_create_part", part_id="p", name="P", generator="plate")

    changed = call("cad_update_part", part_id="p", parameters={"length": design.mm(100)})
    part = Part.model_validate(changed["part"])
    assert part.parameters["length"] == Quantity(value=100, unit="mm")
    assert part.parameters["width"] == Quantity(value=60, unit="mm")
    assert part.mass and part.mass.m_as("g") == pytest.approx(10)  # the given mass is kept

    switched = call("cad_update_part", part_id="p", generator="shaft", parameters={"length": design.mm(30)})
    assert switched["part"]["generator"] == "shaft"
    assert "width" not in switched["part"]["parameters"]
    assert call("cad_get_part", part_id="p")["script"] is None
    with pytest.raises(NotFound):
        call("cad_get_part", part_id="missing")


def test_scripts_go_through_the_sandbox(call, store):
    with pytest.raises(SandboxViolation):
        call("cad_create_part", part_id="bad", name="Bad", script="import os\ndef build():\n    pass\n")
    with pytest.raises(NotFound):
        store.load_part("bad")
    source = "from build123d import Box\ndef build(size=10.0):\n    return Box(size, size, size)\n"
    call("cad_create_part", part_id="cube", name="Cube", script=source, parameters={"size": design.mm(20)})
    out = call("cad_get_part", part_id="cube")
    assert out["script"] == source
    assert Quantity(**out["report"]["volume"]).m_as("mm^3") == pytest.approx(8000)


def test_assembly_edits(call, store):
    call("cad_create_part", part_id="cube", name="Cube", generator="box")
    for name in "ab":
        call("assembly_add_part", id=name, part_id="cube")
    call("assembly_add_joint", id="hinge", kind="revolute", parent="a", child="b")
    with pytest.raises(ValidationFailed, match="child of two joints"):
        call("assembly_add_joint", id="second", kind="fixed", child="b")
    call("assembly_set_actuator", id="m", joint_id="hinge", kind="stepper", gear_ratio=2)
    call("assembly_set_actuator", id="m", joint_id="hinge", kind="stepper", gear_ratio=5)
    call("assembly_set_load", id="l", instance_id="b", kind="payload", magnitude=design.grams(100))
    assembly = store.load_assembly()
    assert [a.gear_ratio for a in assembly.actuators] == [5]
    assert [j.id for j in assembly.joints] == ["hinge"]  # the refused joint wasn't saved

    # A joint can be changed without losing its actuator.
    limits = {"lower": design.deg(-10), "upper": design.deg(20)}
    origin = {"value": [0, 0, 5], "unit": "mm"}
    joint = call("assembly_update_joint", id="hinge", limits=limits, origin=origin)["joint"]
    assert joint["limits"]["upper"] == design.deg(20) and joint["axis"] == [0, 0, 1]
    call("assembly_update_joint", id="hinge", friction=design.qty(0.02, "N*m"))
    assembly = store.load_assembly()
    changed = assembly.joints[0]
    assert changed.limits and changed.friction and changed.origin.value == [0, 0, 5]
    assert [a.gear_ratio for a in assembly.actuators] == [5]
    for bad, message in (
        ({"limits": {"lower": design.deg(20), "upper": design.deg(-10)}}, "above"),
        ({"axis": [0, 0, 3]}, "axis"),
        ({}, "something to change"),
        ({"limits": limits, "clear": ["limits"]}, "both given and cleared"),
    ):
        with pytest.raises(ValidationFailed) as info:
            call("assembly_update_joint", id="hinge", **bad)
        assert message in f"{info.value.message} {info.value.details}"
    assert store.load_assembly() == assembly  # refused changes aren't saved
    with pytest.raises(NotFound):
        call("assembly_update_joint", id="nope", efficiency=0.5)
    assert call("assembly_update_joint", id="hinge", clear=["limits"])["joint"]["limits"] is None

    out = call("assembly_remove", kind="instance", id="b")
    assert out == {"instances": ["a"], "joints": [], "actuators": [], "loads": []}
    left = store.load_assembly()
    assert [i.id for i in left.instances] == ["a"]
    assert not left.joints and not left.actuators and not left.loads


def test_design_tools_are_locked_before_g3(workspace):
    project = workspace.create("Early")
    args = {"part_id": "p", "name": "P", "generator": "plate"}
    with pytest.raises(GateLocked):
        call_tool("cad_create_part", args, ToolContext(workspace, project.id))
