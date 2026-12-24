import math
from pathlib import Path
from typing import Any

import pytest
from forge_core.errors import Conflict, GateLocked, NotFound, ValidationFailed
from forge_core.schemas import Gate
from forge_core.store import ProjectStore, Workspace
from forge_core.units import q
from forge_core.workflow import start_by_hand
from forge_tools import ToolContext, call_tool
from forge_tools.mechanical import part_shape


def mm(*v: float) -> dict[str, Any]:
    return {"value": list(v) if len(v) != 1 else v[0], "unit": "mm"}


@pytest.fixture
def store(tmp_path: Path) -> ProjectStore:
    return Workspace(tmp_path / "projects").create("Mine")


def call(store: ProjectStore, name: str, /, **args: Any) -> dict[str, Any]:
    return call_tool(name, args, ToolContext(Workspace(store.root.parent), store.id, actor="user"))


def block(store: ProjectStore) -> None:
    sizes = {"length": mm(40), "width": mm(30), "height": mm(10)}
    call(store, "cad_create_part", part_id="block", name="Block", generator="box", parameters=sizes)


def volume(store: ProjectStore) -> float:
    return sum(s.volume for s in part_shape(store, "block").solids())


def test_the_user_starts_without_an_agent(store: ProjectStore) -> None:
    with pytest.raises(GateLocked):
        block(store)
    decision = start_by_hand(store, "mechanical", q("200 mm"))
    assert decision.gate is Gate.G1 and decision.actor == "user" and decision.signature
    project = store.load_project()
    assert project.kind == "mechanical" and list(project.approved_gates) == [Gate.G1]
    block(store)  # the 3D stages are open, and the last gate still needs its evidence
    with pytest.raises(Conflict):
        start_by_hand(store, "circuit")
    needs = store.load_requirements()
    assert [n.id for n in needs] == ["SIZE-X", "SIZE-Y", "SIZE-Z"] and needs[0].source == "user"


def test_a_3d_project_needs_a_size(store: ProjectStore) -> None:
    with pytest.raises(ValidationFailed, match="how large"):
        start_by_hand(store, "mechanical")
    assert start_by_hand(store, "circuit").kind == "circuit"


def test_holes_are_drilled_and_filled(store: ProjectStore) -> None:
    start_by_hand(store, "mechanical", q("200 mm"))
    block(store)
    whole = volume(store)
    top = call(store, "cad_get_part", part_id="block")["part"]["bounding_box"]["max"]["value"][2]
    through = call(store, "cad_drill_hole", part_id="block", point=mm(5, 5, top), diameter=mm(6))
    assert through["through"] and whole - volume(store) == pytest.approx(math.pi * 9 * 10, rel=1e-3)
    blind = call(store, "cad_drill_hole", part_id="block", point=mm(-10, 0, top), diameter=mm(4), depth=mm(3))
    assert not blind["through"]
    assert whole - volume(store) == pytest.approx(math.pi * (90 + 12), rel=1e-3)
    spot = call(store, "cad_describe_point", part_id="block", point=mm(8, 5, top - 5))["spot"]
    assert spot["joint"] == through["hole_id"] and "drilled by hand" in spot["description"]
    # The holes stay when the size changes, and one of them can go again.
    call(store, "cad_set_dimensions", part_id="block", values={"length": mm(60)})
    assert 60 * 30 * 10 - volume(store) == pytest.approx(math.pi * (90 + 12), rel=1e-3)
    call(store, "cad_fill_hole", part_id="block", hole_id=through["hole_id"])
    assert 60 * 30 * 10 - volume(store) == pytest.approx(math.pi * 12, rel=1e-3)
    with pytest.raises(NotFound):
        call(store, "cad_fill_hole", part_id="block", hole_id=through["hole_id"])


def test_what_cannot_be_drilled(store: ProjectStore) -> None:
    start_by_hand(store, "mechanical", q("200 mm"))
    sizes = {"diameter": mm(20), "length": mm(30)}
    names = {g["name"]: g for g in call(store, "cad_list_generators")["generators"]}
    known = {p["name"] for p in names["shaft"]["params"]}
    call(store, "cad_create_part", part_id="rod", name="Rod", generator="shaft",
         parameters={k: v for k, v in sizes.items() if k in known})  # fmt: skip
    box = call(store, "cad_get_part", part_id="rod")["part"]["bounding_box"]
    side = [box["max"]["value"][0], 0, (box["min"]["value"][2] + box["max"]["value"][2]) / 2]
    with pytest.raises(ValidationFailed, match="flat"):
        call(store, "cad_drill_hole", part_id="rod", point=mm(*side), diameter=mm(3))
    block(store)
    with pytest.raises(ValidationFailed):
        call(store, "cad_drill_hole", part_id="block", point=mm(0, 0, 10), diameter=mm(200))
