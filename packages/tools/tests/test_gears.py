"""A gear that meshes: checked on the solids, through a turn, and not by the formula that placed it."""

from pathlib import Path
from typing import Any

import pytest
from forge_core.errors import ForgeError
from forge_core.store import ProjectStore, Workspace
from forge_core.units import q
from forge_core.workflow import start_by_hand
from forge_tools import ToolContext, call_tool

HALF = 0.7071067811865476


def mm(value: Any) -> dict[str, Any]:
    return {"value": value, "unit": "mm"}


def deg(value: float) -> dict[str, Any]:
    return {"value": value, "unit": "deg"}


def call(store: ProjectStore, tool: str, /, **args: Any) -> dict[str, Any]:
    return call_tool(tool, args, ToolContext(Workspace(store.root.parent), store.id, actor="user"))


@pytest.fixture
def store(tmp_path: Path) -> ProjectStore:
    made = Workspace(tmp_path / "projects").create("Gears")
    start_by_hand(made, "mechanical", q("500 mm"))
    sizes = {"module": mm(2), "teeth": 18, "width": mm(6), "bore": mm(5)}
    call(made, "cad_create_part", part_id="pinion", name="Pinion", generator="spur_gear", parameters=sizes)
    return made


def place(store: ProjectStore, rotation: list[float]) -> None:
    where = {"translation": mm([3, -7, 11]), "rotation": rotation}
    call(store, "assembly_add_part", id="pinion", part_id="pinion", transform=where)


def overlaps(store: ProjectStore) -> list[dict[str, Any]]:
    """In six poses, at six places of a tooth. With 0.1 mm of play they never touch."""
    poses = [{"pinion-joint": deg(v * 23)} for v in range(1, 6)]
    out = call(store, "assembly_check_interference", sweep_steps=1, poses=poses)
    return out["report"]["interferences"]


@pytest.mark.parametrize(
    ("rotation", "teeth", "direction"),
    [
        ([1, 0, 0, 0], 36, 0),
        ([1, 0, 0, 0], 25, 73),
        ([0.9914448613738104, 0, 0, 0.13052619222005157], 31, 200),  # turned by 15 degrees
        ([HALF, 0, HALF, 0], 40, 45),  # its axis is x
        ([0.5, 0.5, 0.5, 0.5], 19, 111),
    ],
)
def test_the_teeth_mesh_all_the_way(
    store: ProjectStore, rotation: list[float], teeth: int, direction: float
) -> None:
    place(store, rotation)
    out = call(store, "assembly_add_gear", instance_id="pinion", teeth=teeth, direction=deg(direction))
    assert out["distance"]["value"] == 18 + teeth and out["ratio"] == pytest.approx(-teeth / 18)
    assert not overlaps(store)
    # The other way round it would crash, so the test above says something.
    call(store, "assembly_update_joint", id=out["joints"][-1], ratio=teeth / 18)
    assert overlaps(store)


def test_a_train_of_three_and_the_same_part_twice(store: ProjectStore) -> None:
    place(store, [1, 0, 0, 0])
    second = call(store, "assembly_add_gear", instance_id="pinion", teeth=30, direction=deg(20))
    assert second["joints"] == ["pinion-joint", "gear-30-joint", "pinion-gear-30"]
    third = call(store, "assembly_add_gear", instance_id=second["instance_id"], teeth=30, direction=deg(80))
    assert third["part_id"] == second["part_id"] and third["instance_id"] == "gear-30-2"
    assert len(third["joints"]) == 2 and not overlaps(store)
    # Removing one takes its joint and its coupling along.
    call(store, "assembly_remove", kind="instance", id="gear-30-2")
    assert [j.id for j in store.load_assembly().joints] == second["joints"]


def test_a_gear_that_was_joined_to_a_knob_still_counts(store: ProjectStore) -> None:
    place(store, [1, 0, 0, 0])
    call(store, "cad_create_part", part_id="knob", name="Knob", generator="cylinder",
         parameters={"diameter": mm(12), "height": mm(10)})  # fmt: skip
    call(store, "assembly_add_part", id="knob", part_id="knob", transform={"translation": mm([3, -7, 16])})
    call(store, "cad_combine_parts", first="pinion", second="knob", way="join")
    call(store, "assembly_add_gear", instance_id="pinion", teeth=24)
    assert not overlaps(store)
    with pytest.raises(ForgeError, match="isn't a gear"):
        call(store, "cad_create_part", part_id="b", name="Box", generator="box")
        call(store, "assembly_add_part", id="b", part_id="b")
        call(store, "assembly_add_gear", instance_id="b", teeth=24)


def test_what_cannot_work_changes_nothing(store: ProjectStore) -> None:
    place(store, [1, 0, 0, 0])
    before = store.load_assembly()
    with pytest.raises(ForgeError, match="undercutting"):
        call(store, "assembly_add_gear", instance_id="pinion", teeth=9)
    assert store.load_assembly() == before and len(store.list_parts()) == 1
    joint = {"id": "j", "child": "pinion", "origin": mm([0, 0, 0])}
    for kind, words in (("fixed", "doesn't turn"), ("revolute", "own middle")):
        call(store, "assembly_add_joint", kind=kind, **joint)
        with pytest.raises(ForgeError, match=words):
            call(store, "assembly_add_gear", instance_id="pinion", teeth=20)
        call(store, "assembly_remove", kind="joint", id="j")


def test_a_gear_with_a_mass_of_its_own_is_not_used_again(store: ProjectStore) -> None:
    place(store, [1, 0, 0, 0])
    first = call(store, "assembly_add_gear", instance_id="pinion", teeth=20)["part_id"]
    assert (
        call(store, "assembly_add_gear", instance_id="pinion", teeth=20, direction=deg(120))["part_id"]
        == first
    )
    call(store, "cad_update_part", part_id=first, mass={"value": 500, "unit": "g"})
    other = call(store, "assembly_add_gear", instance_id="pinion", teeth=20, direction=deg(240))["part_id"]
    assert other != first and (mass := store.load_part(other).mass) and mass.m_as("g") < 50
