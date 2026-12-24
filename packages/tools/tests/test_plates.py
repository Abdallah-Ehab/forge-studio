import zipfile
from pathlib import Path
from typing import Any

import pytest
from forge_core.errors import NotFound, ValidationFailed
from forge_core.schemas import Part, PartInstance
from forge_core.store import ProjectStore, Workspace
from forge_mechanical.geometry import bounding_box, save_shape
from forge_mechanical.stdlib import box, plate
from forge_tools import ToolContext, call_tool


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ProjectStore:
    monkeypatch.setenv("FORGE_CONFIG_DIR", str(tmp_path / "config"))
    store = Workspace(tmp_path / "projects").create("Demo")
    add(store, "arm", box(100, 20, 20))
    add(store, "lid", plate(60, 40, 5))
    add(store, "beam", box(900, 20, 20))
    add(store, "screw", box(3, 3, 10), generator="cap_screw", material="steel")
    with store.edit_assembly() as assembly:
        used = ("arm", "lid", "lid", "beam", "screw")
        assembly.instances = [PartInstance(id=f"i{n}", part_id=p) for n, p in enumerate(used)]
    return store


def add(store: ProjectStore, part_id: str, shape: Any, **fields: Any) -> None:
    save_shape(shape, store.artifact_path("mechanical", "exports", f"{part_id}.brep"))
    fields = {"material": "pla", "bounding_box": bounding_box(shape), **fields}
    store.save_part(Part(id=part_id, name=part_id.title(), **fields))


def _call(store: ProjectStore, name: str, /, **args: Any) -> dict[str, Any]:
    return call_tool(name, args, ToolContext(Workspace(store.root.parent), store.id, actor="agent"))


def test_a_printer_and_a_material_are_needed(store: ProjectStore) -> None:
    with pytest.raises(ValidationFailed, match="printer"):
        _call(store, "print_arrange_beds")
    _call(store, "print_choose_profiles", printer_id="prusa-mk4s")
    with pytest.raises(ValidationFailed, match="material"):
        _call(store, "print_arrange_beds")


def test_every_piece_gets_a_place_and_the_rest_a_reason(store: ProjectStore) -> None:
    _call(store, "print_choose_profiles", printer_id="prusa-mk4s", material_id="pla")
    out = _call(store, "print_arrange_beds")
    (bed,) = out["beds"]
    assert sorted(p["part_id"] for p in bed["parts"]) == ["arm", "lid", "lid"]
    assert out["left_out"] == ["Beam: too large for the Prusa MK4S"]  # and no word about the screw
    for p in bed["parts"]:
        assert all(
            0 <= x <= out["bed_x"]["value"] and 0 <= y <= out["bed_y"]["value"] for x, y in p["outline"]
        )
    with zipfile.ZipFile(store.root / bed["path"]) as archive:
        assert archive.read("3D/3dmodel.model").count(b"<item ") == 3


def test_materials_are_printed_apart_and_parts_can_be_chosen(store: ProjectStore) -> None:
    _call(store, "print_choose_profiles", printer_id="prusa-mk4s", material_id="pla")
    _call(store, "print_set_part", part_id="lid", material_id="petg")
    out = _call(store, "print_arrange_beds", part_ids=["arm", "lid", "screw"])
    assert [(b["material"], len(b["parts"])) for b in out["beds"]] == [("PETG", 2), ("PLA", 1)]
    assert len({b["path"] for b in out["beds"]}) == 2
    assert out["left_out"] == ["Screw: it's bought"]
    with pytest.raises(NotFound):
        _call(store, "print_arrange_beds", part_ids=["nothing"])
    with pytest.raises(ValidationFailed, match="nothing to put"):
        _call(store, "print_arrange_beds", part_ids=["beam"])
    with pytest.raises(ValidationFailed):
        _call(store, "print_arrange_beds", gap={"value": 0, "unit": "mm"})
