import json
from pathlib import Path
from typing import Any

import pytest
from forge_core.errors import ValidationFailed
from forge_core.schemas import Part
from forge_core.store import ProjectStore, Workspace
from forge_mechanical.geometry import bounding_box, save_shape
from forge_mechanical.stdlib import box
from forge_tools import ToolContext, call_tool
from forge_tools.strength import _known


def _call(store: ProjectStore, name: str, /, **args: Any) -> dict[str, Any]:
    return call_tool(name, args, ToolContext(Workspace(store.root.parent), store.id, actor="agent"))


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ProjectStore:
    monkeypatch.setenv("FORGE_CONFIG_DIR", str(tmp_path / "config"))
    store = Workspace(tmp_path / "projects").create("Demo")
    add(store, "bar", "pla")
    add(store, "metal", "aluminium")
    return store


def add(store: ProjectStore, part_id: str, material: str) -> None:
    shape = box(100, 10, 5)
    save_shape(shape, store.artifact_path("mechanical", "exports", f"{part_id}.brep"))
    part = Part(id=part_id, name=part_id.title(), material=material, bounding_box=bounding_box(shape))
    store.save_part(part)


def at(*v: float) -> dict[str, Any]:
    return {"value": list(v), "unit": "mm"}


def bar(store: ProjectStore, newton: float = 5, **more: Any) -> dict[str, Any]:
    """Held at one end, pushed down at the other."""
    low = store.load_part("bar").bounding_box
    assert low is not None
    z = (low.min.m_as("mm")[2] + low.max.m_as("mm")[2]) / 2
    push = {"point": at(50, 0, z), "force": {"value": newton, "unit": "N"}, "direction": [0, 0, -1]}
    args = {"part_id": "bar", "held": [{"point": at(-50, 0, z)}], "pushes": [push], **more}
    return _call(store, "cad_test_strength", **args)


def test_a_bar_holds_what_the_formula_says(store: ProjectStore) -> None:
    out = bar(store)  # bending stress 12 MPa
    assert out["holds"] == pytest.approx(51 / 12, rel=0.12) and out["holds"] < 51 / 12
    assert out["breaks_at"]["value"] == pytest.approx(5 * out["holds"], rel=0.01)
    assert out["moved"]["value"] == pytest.approx(6.96, rel=0.05)
    assert out["weakest"]["value"][0] < -45 and not out["layers_part_first"]
    run = out["run"]
    assert run["kind"] == "strength" and run["verdict"] == "pass" and run["design_hash"] is None
    assert any("Prusament PLA" in a for a in run["assumptions"])
    view = json.loads((store.root / out["view"]).read_text())
    assert view["part_id"] == "bar" and view["points"] and view["used"]


def test_something_that_falls_counts_more_than_its_weight(store: ProjectStore) -> None:
    low = store.load_part("bar").bounding_box
    assert low is not None
    z = (low.min.m_as("mm")[2] + low.max.m_as("mm")[2]) / 2
    push = {
        "point": at(50, 0, z), "force": {"value": 0.5, "unit": "N"}, "direction": [0, 0, -1],
        "falls_from": {"value": 5, "unit": "cm"},
    }  # fmt: skip
    calm, hit = bar(store, 0.5), bar(store, pushes=[push])
    times = 1 + (1 + 2 * 50 / 0.696) ** 0.5  # it gives way by 0.696 mm under the weight at rest
    assert calm["blow"] is None and hit["blow"] == pytest.approx(times, rel=0.03)
    assert hit["holds"] == pytest.approx(calm["holds"] / times, rel=0.03)
    assert hit["moved"]["value"] == pytest.approx(calm["moved"]["value"] * times, rel=0.03)
    # The weight that breaks it, dropped from there, is not the force that breaks it.
    assert hit["breaks_at"]["value"] == pytest.approx(calm["breaks_at"]["value"], rel=0.03)
    assert any("times its weight" in a for a in hit["advice"])
    notes = " ".join(hit["run"]["assumptions"])
    assert "A blow" in notes and "slow push" not in notes
    with pytest.raises(ValidationFailed, match="one thing that falls"):
        bar(store, pushes=[push, push])


def test_a_larger_load_fails_and_gets_advice(store: ProjectStore) -> None:
    out = bar(store, 20, max_bend={"value": 1, "unit": "mm"})
    assert out["run"]["verdict"] == "fail" and [c["passed"] for c in out["run"]["checks"]] == [False, False]
    assert any("stronger" in a for a in out["advice"])
    assert any("small bends" in a for a in out["advice"])


def test_standing_layers_come_apart_first(store: ProjectStore) -> None:
    lying, standing = bar(store), bar(store, build_direction=[1, 0, 0])
    assert standing["layers_part_first"]
    assert standing["holds"] == pytest.approx(lying["holds"] * 17 / 51, rel=0.1)
    assert any("times as much" in a for a in standing["advice"])


def test_a_metal_needs_numbers_with_a_source(store: ProjectStore) -> None:
    with pytest.raises(ValidationFailed, match="no strength numbers for aluminium"):
        bar(store, part_id="metal")
    numbers = {"stiffness": {"value": 69, "unit": "GPa"}, "strength": {"value": 200, "unit": "MPa"}}
    out = bar(store, part_id="metal", material={**numbers, "source": "a data sheet"})
    assert out["holds"] == pytest.approx(200 / 12, rel=0.12) and not out["layers_part_first"]
    assert not any("infill" in a for a in out["run"]["assumptions"])


def test_bad_input_is_refused(store: ProjectStore) -> None:
    with pytest.raises(ValidationFailed, match="no surface"):
        bar(store, held=[{"point": at(-80, 0, 0)}])
    for newton in (0, -3):
        with pytest.raises(ValidationFailed):
            bar(store, newton)


def test_every_known_plastic_has_a_source() -> None:
    for name, numbers in _known().items():
        assert numbers.source.startswith("https://"), name
        assert numbers.across.m_as("MPa") < numbers.along.m_as("MPa")
        assert 1000 < numbers.stiffness.m_as("MPa") < 4000
