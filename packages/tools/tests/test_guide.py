import zipfile
from pathlib import Path
from typing import Any

import pytest
from forge_core.errors import ValidationFailed
from forge_core.schemas import Joint, Net, Part, PartInstance, PinRef, PowerRail
from forge_core.store import ProjectStore, Workspace
from forge_core.units import QuantityVec3, q
from forge_electronics.circuit import add_component
from forge_mechanical.geometry import bounding_box, save_shape
from forge_mechanical.stdlib import box
from forge_tools import ToolContext, call_tool


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ProjectStore:
    monkeypatch.setenv("FORGE_CONFIG_DIR", str(tmp_path / "config"))
    return Workspace(tmp_path / "projects").create("Lamp <1>")


def _call(store: ProjectStore, name: str, /, **args: Any) -> dict[str, Any]:
    return call_tool(name, args, ToolContext(Workspace(store.root.parent), store.id, actor="agent"))


def _guide(store: ProjectStore) -> dict[str, Any]:
    return _call(store, "outputs_build_guide")["guide"]


def add_parts(store: ProjectStore) -> None:
    for part_id, material in (("base", "pla"), ("arm", "pla"), ("weight", "steel")):
        shape = box(40, 20, 5)
        save_shape(shape, store.artifact_path("mechanical", "exports", f"{part_id}.brep"))
        part = Part(id=part_id, name=part_id.title(), material=material, bounding_box=bounding_box(shape))
        store.save_part(part)
    with store.edit_assembly() as a:
        a.instances = [PartInstance(id=p, part_id=p) for p in ("base", "arm", "weight")]
        for n, i in enumerate(a.instances):
            i.transform.translation = QuantityVec3.of(0, 0, 6 * n, "mm")
        a.joints = [
            Joint(id="swing", kind="revolute", parent="base", child="arm"),
            Joint(id="stuck", kind="fixed", parent="arm", child="weight"),
        ]


def test_nothing_to_build(store: ProjectStore) -> None:
    with pytest.raises(ValidationFailed, match="nothing to build"):
        _guide(store)


def test_the_steps_and_what_is_needed(store: ProjectStore) -> None:
    add_parts(store)
    guide = _guide(store)
    assert [s["title"] for s in guide["steps"]] == ["Base", "Arm", "Weight"]
    assert any("turn freely" in t for t in guide["steps"][1]["text"])
    assert [n["name"] for n in guide["buy"]] == ["Weight"]
    assert {n["name"] for n in guide["print"]} == {"Base", "Arm"}
    assert not guide["final"] and not guide["wires"]
    first = [store.root / s["picture"] for s in guide["steps"]]
    assert all(p.read_bytes().startswith(b"\x89PNG") for p in first)
    times = [p.stat().st_mtime_ns for p in first]
    assert [store.root.joinpath(s["picture"]).stat().st_mtime_ns for s in _guide(store)["steps"]] == times

    page = (store.root / guide["file"]).read_text()
    assert "Lamp &lt;1&gt;" in page and "<script" not in page and page.count("data:image/png") == 3
    with store.edit_assembly() as a:
        a.instances[2].transform.translation = QuantityVec3.of(5, 0, 12, "mm")
    new = _guide(store)["steps"][0]["picture"]
    assert new != guide["steps"][0]["picture"] and not first[0].exists()  # old pictures are cleaned up


def test_every_connection_is_in_the_list_of_wires(store: ProjectStore) -> None:
    with store.edit_circuit() as circuit:
        add_component(circuit, "generic-dc-source", "PS1")
        add_component(circuit, "resistor-generic", "R1", q("220 ohm"))
        add_component(circuit, "resistor-generic", "R2", q("220 ohm"))
        add_component(circuit, "kingbright-wp7113id", "D1")
        add_component(circuit, "kingbright-wp7113id", "D2")
        for net, pins, kind in (
            ("5V", "PS1.V+ R1.1 R2.1", "power"),
            ("A", "R1.2 D1.A", "signal"),
            ("B", "R2.2 D2.A", "signal"),
            ("GND", "PS1.V- D1.K D2.K", "ground"),
        ):
            ends = [PinRef(ref=p.split(".")[0], pin=p.split(".")[1]) for p in pins.split()]
            circuit.nets.append(Net(name=net, pins=ends, kind=kind))  # type: ignore[arg-type]
        circuit.rails.append(PowerRail(net="5V", voltage=q("5 V"), max_current=q("0.5 A")))
    guide = _guide(store)
    found = [(w["net"], w["color"], w["b"]["ref"]) for w in guide["wires"]]
    assert [f[0] for f in found] == ["GND", "GND", "A", "B", "5V", "5V"]  # power comes last
    assert found[0][1] == "black" and found[-1][1] == "red" and found[2][1] != found[3][1]
    # Together, the wires join exactly the pins of each net.
    for net in store.load_circuit().nets:
        ends = {
            (e["ref"], e["pin"]) for w in guide["wires"] if w["net"] == net.name for e in (w["a"], w["b"])
        }
        assert ends == {(p.ref, p.pin) for p in net.pins}
    legs = {e["pin"]: e["note"] for w in guide["wires"] for e in (w["a"], w["b"]) if e["ref"] == "D1"}
    assert "long leg" in legs["A"] and "short leg" in legs["K"]
    resistors = next(n for n in guide["buy"] if "R1" in n["detail"])
    assert resistors["quantity"] == 2 and "220 ohm (R1, R2)" in resistors["detail"]
    assert any("5 V" in t and "0.5 A" in t for t in guide["first_test"])


def test_the_guide_follows_the_users_draft(store: ProjectStore) -> None:
    made = _call(store, "project_start_example", example_id="first-light")["project"]["id"]
    draft = Workspace(store.root.parent).open(made)
    guide = _guide(draft)
    assert len(guide["wires"]) == 4 and not guide["final"] and not draft.load_circuit().components


def test_only_results_of_the_present_design_count(store: ProjectStore) -> None:
    add_parts(store)
    size = {"id": "R1", "text": "At most 60 mm long", "category": "constraint", "tags": ["geometry"],
            "comparator": "le", "target": {"value": 60, "unit": "mm"}}  # fmt: skip
    _call(
        store, "requirements_set", requirements=[size, {"id": "R2", "text": "Nice", "category": "constraint"}]
    )
    states = lambda: {v["requirement"]: v["state"] for v in _guide(store)["verdicts"]}  # noqa: E731
    assert states() == {"R1": "not_checked", "R2": "not_checked"}
    measure = [{"requirement_id": "R1", "measure": {"kind": "size", "axis": "x"}}]
    _call(store, "cad_check_requirements", measurements=measure)
    assert states() == {"R1": "passed", "R2": "not_checked"}
    with store.edit_assembly() as a:
        a.instances[2].transform.translation = QuantityVec3.of(50, 0, 12, "mm")
    assert states()["R1"] == "not_checked"
    _call(store, "cad_check_requirements", measurements=measure)
    assert states()["R1"] == "failed"


def test_the_page_is_part_of_the_download(store: ProjectStore) -> None:
    add_parts(store)
    out = _call(store, "outputs_export", contents=["guide"])
    assert out["files"] == ["build-guide.html"]
    with zipfile.ZipFile(store.root / out["path"]) as archive:
        assert b"Put it together" in archive.read("build-guide.html")
