import io
import zipfile
from pathlib import Path
from typing import Any

import pytest
from build123d import Box, Location, Shell
from forge_core.errors import NotFound, ValidationFailed
from forge_core.schemas import Part, PartInstance
from forge_core.store import ProjectStore, Workspace
from forge_mechanical.geometry import bounding_box, save_shape
from forge_mechanical.stdlib import box, plate
from forge_tools import ToolContext, call_tool
from forge_tools.print_profiles import MATERIAL_NUMBERS, PRINTER_NUMBERS, all_profiles

MINE = {
    "id": "mine", "name": "My printer", "nozzle": {"value": 0.6, "unit": "mm"},
    "layer_height": {"value": 0.3, "unit": "mm"},
    **{side: {"value": 12, "unit": "cm"} for side in ("bed_x", "bed_y", "height")},
}  # fmt: skip


@pytest.fixture
def store(tmp_path: Path) -> ProjectStore:
    store = Workspace(tmp_path / "projects").create("Demo")
    add(store, "arm", box(200, 20, 20))
    add(store, "lid", plate(60, 40, 0.8))
    add(store, "screw", box(3, 3, 10), generator="cap_screw", material="steel")
    with store.edit_assembly() as assembly:
        used = ("arm", "lid", "lid", "screw")
        assembly.instances = [PartInstance(id=f"i{n}", part_id=p) for n, p in enumerate(used)]
    return store


def add(store: ProjectStore, part_id: str, shape: Any, **fields: Any) -> None:
    save_shape(shape, store.artifact_path("mechanical", "exports", f"{part_id}.brep"))
    fields = {"material": "pla", "bounding_box": bounding_box(shape), **fields}
    store.save_part(Part(id=part_id, name=part_id.title(), **fields))


def _call(store: ProjectStore, name: str, /, actor: Any = "agent", **args: Any) -> dict[str, Any]:
    return call_tool(name, args, ToolContext(Workspace(store.root.parent), store.id, actor=actor))


def _checks(store: ProjectStore, part_id: str) -> dict[str, dict[str, str]]:
    part = _call(store, "print_check_parts", part_ids=[part_id])["parts"][0]
    return {c["id"]: c for c in part["checks"]}


def _status(store: ProjectStore, part_id: str) -> dict[str, str]:
    return {k: c["status"] for k, c in _checks(store, part_id).items()}


def test_presets_name_their_source_or_say_that_there_is_none() -> None:
    profiles = all_profiles()
    assert len(profiles.printers) >= 3 and len(profiles.materials) >= 3
    ids = [p.id for p in (*profiles.printers, *profiles.materials)]
    assert len(set(ids)) == len(ids)
    for items, numbers in ((profiles.printers, PRINTER_NUMBERS), (profiles.materials, MATERIAL_NUMBERS)):
        for profile in items:
            assert profile.origin == "preset"
            missing = {n for n in numbers if getattr(profile, n) is not None} - set(profile.unverified)
            assert profile.sources or not missing, profile.id


def test_nothing_is_assumed_before_a_profile_is_chosen(store: ProjectStore) -> None:
    out = _call(store, "print_check_parts")
    assert out["plan"] == {"printer": None, "material": None, "chosen_by": None, "parts": {}}
    arm = next(p for p in out["parts"] if p["part_id"] == "arm")
    assert arm["weight"] is None and arm["orientation"] is None and arm["material"] is None
    assert {c["id"]: c["status"] for c in arm["checks"]} == {
        "bed": "not_checked", "wall": "not_checked", "overhang": "not_checked", "mesh": "ok",
    }  # fmt: skip


def test_another_profile_gives_other_results(store: ProjectStore) -> None:
    _call(store, "print_choose_profiles", printer_id="bambu-lab-a1-mini", material_id="pla")
    assert _status(store, "arm") == {"bed": "ok", "wall": "ok", "overhang": "ok", "mesh": "ok"}
    lid = _checks(store, "lid")
    assert lid["wall"]["status"] == "problem" and "about 0.80 mm" in lid["wall"]["text"]
    assert "nozzle" not in lid["wall"]["text"]

    thin = _call(store, "print_list_profiles")["materials"][0] | {
        "id": "thin", "min_wall": {"value": 0.8, "unit": "mm"}, "sources": [],
    }  # fmt: skip
    _call(store, "print_save_profile", printer=MINE)
    _call(store, "print_save_profile", material=thin)
    plan = _call(store, "print_choose_profiles", printer_id="mine", material_id="thin")["plan"]
    assert plan["chosen_by"] == "agent" and store.load_print_plan().model_dump(mode="json") == plan
    assert _status(store, "lid")["wall"] == "ok"
    arm = _checks(store, "arm")
    assert arm["bed"]["status"] == "problem" and "120 × 120 × 120 mm" in arm["bed"]["text"]


def test_overhang_and_orientation(store: ProjectStore) -> None:
    table = Location((0, 0, 20)) * Box(60, 60, 4) + Location((0, 0, 9)) * Box(8, 8, 18)
    ring = Box(40, 40, 40) - Box(30, 30, 30)  # hollow and closed, so any way up has a ceiling inside
    add(store, "table", table)
    add(store, "ring", ring)
    _call(store, "print_choose_profiles", printer_id="prusa-mk4s", material_id="petg")
    part = _call(store, "print_check_parts", part_ids=["table"])["parts"][0]
    way = part["orientation"]
    assert way["down"] == [0, 0, 1] and not way["as_drawn"] and "top (+Z)" in way["text"]
    assert "Nothing needs support" in way["reason"] and "As drawn, it would be 35 cm²" in way["reason"]
    assert _checks(store, "table")["material"]["status"] == "warning"  # designed in PLA
    ring_checks = _checks(store, "ring")
    assert ring_checks["overhang"]["status"] == "warning" and "900 mm²" in ring_checks["overhang"]["text"]


def test_an_open_surface_is_reported(store: ProjectStore) -> None:
    add(store, "open", Shell(Box(10, 10, 10).faces()[1:]))
    _call(store, "print_choose_profiles", printer_id="prusa-mk4s", material_id="pla")
    part = _call(store, "print_check_parts", part_ids=["open"])["parts"][0]
    assert {c["id"]: c["status"] for c in part["checks"]}["mesh"] == "problem"
    assert part["weight"] is None  # without a closed surface there is no volume


def test_a_changed_part_is_measured_again(store: ProjectStore) -> None:
    _call(store, "print_choose_profiles", material_id="pla")
    assert _status(store, "lid")["wall"] == "problem"
    add(store, "lid", plate(60, 40, 3))
    assert _status(store, "lid")["wall"] == "ok"
    (store.root / "mechanical" / "exports" / "lid.brep").unlink()
    assert _status(store, "lid") == {"mesh": "not_checked"}


def test_print_or_buy(store: ProjectStore) -> None:
    def parts() -> dict[str, dict[str, Any]]:
        return {p["part_id"]: p for p in _call(store, "print_check_parts")["parts"]}

    before = parts()
    assert {k: (p["make"], p["quantity"], p["guessed"]) for k, p in before.items()} == {
        "arm": ("print", 1, True), "lid": ("print", 2, True), "screw": ("buy", 1, True),
    }  # fmt: skip
    assert before["screw"]["checks"] == []
    _call(store, "print_choose_profiles", printer_id="prusa-mk4s", material_id="pla")
    _call(store, "print_set_part", part_id="arm", make="buy")
    _call(store, "print_set_part", part_id="screw", make="print", material_id="petg")
    after = parts()
    assert (after["arm"]["make"], after["arm"]["guessed"], after["arm"]["checks"]) == ("buy", False, [])
    screw = after["screw"]
    assert screw["material"]["id"] == "petg" and screw["own_material"]
    assert screw["weight"]["value"] == pytest.approx(3 * 3 * 10 * 1.25e-3, abs=0.01)

    out = _call(store, "outputs_export", contents=["print", "parts_list"])
    assert {"print/lid_x2.stl", "print/screw.stl"} == {f for f in out["files"] if f.startswith("print/")}
    with zipfile.ZipFile(io.BytesIO(store.resolve(out["path"]).read_bytes())) as archive:
        rows = archive.read("parts_list.csv").decode("utf-8-sig").splitlines()
    assert any(r.startswith("1,Arm,buying or machining") for r in rows)
    assert any(r.startswith("1,Screw,3D printing") for r in rows)

    _call(store, "print_set_part", part_id="arm", make="guess")
    _call(store, "print_set_part", part_id="screw", make="guess", use_project_material=True)
    assert store.load_print_plan().parts == {}
    assert [e.type for e in store.events.read()].count("print.changed") == 5


def test_only_printable_plastics_are_printed_by_default(store: ProjectStore) -> None:
    """Boards and steel parts of the user's own have no component either."""
    for material in ("circuit_board", "steel", "rubber"):
        add(store, material, box(20, 20, 2), material=material)
    made = {p["part_id"]: p["make"] for p in _call(store, "print_check_parts")["parts"]}
    assert [made[m] for m in ("circuit_board", "steel", "rubber", "arm")] == ["buy", "buy", "buy", "print"]
    files = _call(store, "outputs_export", contents=["print"])["files"]
    assert not [f for f in files if "board" in f or "steel" in f]
    with pytest.raises(ValidationFailed, match="circuit board"):
        _call(store, "print_set_part", part_id="circuit_board", make="print")


def test_download_of_chosen_parts(store: ProjectStore) -> None:
    out = _call(store, "outputs_export", contents=["print"], part_ids=["lid"])
    assert out["files"] == ["print/lid_x2.stl"] and out["notes"] == []
    assert _call(store, "outputs_export", contents=["print"], part_ids=["lid", "screw"])["notes"]
    with pytest.raises(ValidationFailed, match="nothing to export"):
        _call(store, "outputs_export", contents=["print"], part_ids=["screw"])
    for name in ("outputs_export", "print_check_parts"):
        with pytest.raises(NotFound):
            _call(store, name, part_ids=["nope"])


def test_own_profiles(store: ProjectStore) -> None:
    _call(store, "print_save_profile", printer=MINE)
    saved = all_profiles().printers[-1]
    assert saved.origin == "custom" and set(saved.unverified) == set(PRINTER_NUMBERS)
    _call(store, "print_save_profile", actor="user", printer=MINE | {"name": "Workshop"})
    saved = all_profiles().printers[-1]
    assert (saved.name, saved.unverified, saved.sources) == ("Workshop", [], ["Entered by you"])
    _call(store, "print_save_profile", printer=MINE | {"sources": ["https://example.com"]})
    assert all_profiles().printers[-1].unverified == []

    _call(store, "print_choose_profiles", printer_id="mine")
    assert _call(store, "print_check_parts")["outdated"] == []
    larger = MINE | {"bed_x": {"value": 300, "unit": "mm"}}
    _call(store, "print_save_profile", printer=larger)
    out = _call(store, "print_check_parts")
    assert out["outdated"] == ["mine"] and out["plan"]["printer"]["bed_x"]["value"] == 12
    assert _status(store, "arm")["bed"] == "problem"
    _call(store, "print_choose_profiles", printer_id="mine")
    assert _status(store, "arm")["bed"] == "ok"

    _call(store, "print_remove_profile", kind="printer", id="mine")
    assert "mine" not in {p.id for p in all_profiles().printers}
    assert _status(store, "arm")["bed"] == "ok"  # the project has its own copy
    for kind, name in (("printer", "mine"), ("printer", "prusa-mk4s"), ("material", "pla")):
        with pytest.raises(NotFound):
            _call(store, "print_remove_profile", kind=kind, id=name)


@pytest.mark.parametrize(
    "args",
    [
        {},
        {"printer": MINE | {"id": "prusa-mk4s"}},
        {"printer": MINE | {"bed_x": {"value": 0, "unit": "mm"}}},
        {"printer": MINE | {"bed_x": {"value": 5, "unit": "V"}}},
        {"printer": MINE | {"unverified": ["speed"]}},
    ],
)
def test_bad_profiles(store: ProjectStore, args: dict[str, Any]) -> None:
    with pytest.raises(ValidationFailed):
        _call(store, "print_save_profile", **args)


def test_choosing_needs_a_known_profile(store: ProjectStore) -> None:
    with pytest.raises(NotFound):
        _call(store, "print_choose_profiles", printer_id="nope")
    for name, args in (("print_choose_profiles", {}), ("print_set_part", {"part_id": "arm"})):
        with pytest.raises(ValidationFailed):
            _call(store, name, **args)
    assert not (store.root / "mechanical" / "print.json").exists()
