"""Rows, grids and circles of a part, and cutting all of them out at once."""

from math import cos, pi, radians, sin
from pathlib import Path
from typing import Any

import pytest
from forge_core.errors import ForgeError
from forge_core.store import ProjectStore, Workspace
from forge_core.units import q
from forge_core.workflow import start_by_hand
from forge_tools import ToolContext, call_tool
from forge_tools.copies import copy_project
from forge_tools.mechanical import mechanical_design_hash


def mm(value: Any) -> dict[str, Any]:
    return {"value": value, "unit": "mm"}


def call(store: ProjectStore, tool: str, /, **args: Any) -> dict[str, Any]:
    return call_tool(tool, args, ToolContext(Workspace(store.root.parent), store.id, actor="user"))


@pytest.fixture
def store(tmp_path: Path) -> ProjectStore:
    """A plate, 100 x 100 x 4 mm, and a square peg at x=30 that goes through it."""
    made = Workspace(tmp_path / "projects").create("Repeat")
    start_by_hand(made, "mechanical", q("500 mm"))
    for name, x, size in (("plate", 0, (100, 100, 4)), ("peg", 30, (6, 4, 20))):
        sizes = dict(zip(("length", "width", "height"), map(mm, size), strict=True))
        call(made, "cad_create_part", part_id=name, name=name, generator="box", parameters=sizes)
        call(
            made,
            "assembly_add_part",
            id=name,
            part_id=name,
            transform={"translation": mm([x, 0, -8 * (x > 0)])},
        )
    return made


def spots(store: ProjectStore, part_id: str = "peg") -> dict[str, list[float]]:
    found = [i for i in store.load_assembly().instances if i.part_id == part_id]
    return {i.id: [round(float(v), 4) for v in i.transform.translation.m_as("mm")] for i in found}


def volume(store: ProjectStore, part_id: str) -> float:
    return call(store, "cad_get_part", part_id=part_id)["report"]["volume"]["value"]


def test_a_row_and_a_grid(store: ProjectStore) -> None:
    out = call(store, "assembly_repeat_part", instance_id="peg", row={"count": 3, "step": mm([-10, 0, 0])})
    assert out["instances"] == ["peg-2", "peg-3"]
    assert list(spots(store).values()) == [[30, 0, -8], [20, 0, -8], [10, 0, -8]]
    for name in out["instances"]:
        call(store, "assembly_remove", kind="instance", id=name)
    grid = {"row": {"count": 3, "step": mm([-10, 0, 0])}, "rows": {"count": 2, "step": mm([0, 12, 0])}}
    assert len(call(store, "assembly_repeat_part", instance_id="peg", **grid)["instances"]) == 5
    assert sorted({y for _, y, _ in spots(store).values()}) == [0, 12]


@pytest.mark.parametrize("turn", [True, False])
def test_a_circle_like_spokes_or_like_a_ferris_wheel(store: ProjectStore, turn: bool) -> None:
    circle = {"count": 4, "centre": mm([0, 0, 50]), "turn": turn}  # its height doesn't matter
    call(store, "assembly_repeat_part", instance_id="peg", circle=circle)
    assert list(spots(store).values()) == [[30, 0, -8], [0, 30, -8], [-30, 0, -8], [0, -30, -8]]
    second = store.load_assembly().instances[2].transform.rotation
    assert second == pytest.approx([cos(pi / 4), 0, 0, sin(pi / 4)] if turn else [1, 0, 0, 0], abs=1e-6)


@pytest.mark.parametrize(
    ("axis", "start", "second"), [("x", [0, 9, 0], [0, 0, 9]), ("y", [0, 0, 9], [9, 0, 0])]
)
def test_other_axes_and_a_part_of_a_circle(
    store: ProjectStore, axis: str, start: list[float], second: list[float]
) -> None:
    call(store, "assembly_move_part", instance_id="peg", transform={"translation": mm(start)})
    circle = {"count": 3, "centre": mm([0, 0, 0]), "axis": axis, "angle": {"value": 90, "unit": "deg"}}
    call(store, "assembly_repeat_part", instance_id="peg", circle=circle)
    found = list(spots(store).values())
    half = [(a + b) * cos(radians(45)) for a, b in zip(start, second, strict=True)]
    assert found[1] == pytest.approx(half, abs=1e-3) and found[2] == pytest.approx(second, abs=1e-3)


def test_what_makes_no_sense_is_refused(store: ProjectStore) -> None:
    before = store.load_assembly()
    row, circle = {"count": 3, "step": mm([5, 0, 0])}, {"count": 3, "centre": mm([0, 0, 0])}
    for args in (
        {}, {"row": row, "circle": circle}, {"circle": circle, "rows": row}, {"row": row | {"count": 1}},
        {"row": row | {"step": mm([0, 0, 0])}}, {"row": row | {"count": 200}, "rows": row},
        {"circle": circle | {"angle": {"value": 400, "unit": "deg"}}},
        {"row": row, "rows": row | {"step": mm([0, 0, 0])}}, {"row": row, "rows": row},
        {"circle": circle | {"turn": False, "centre": mm([30, 0, 0])}},
    ):  # fmt: skip
        with pytest.raises(ForgeError):
            call(store, "assembly_repeat_part", instance_id="peg", **args)
    with pytest.raises(ForgeError, match="no part 'leg'"):
        call(store, "assembly_repeat_part", instance_id="leg", row=row)
    assert store.load_assembly() == before


def test_a_ring_of_holes_of_any_shape(store: ProjectStore) -> None:
    call(store, "assembly_repeat_part", instance_id="peg", circle={"count": 8, "centre": mm([0, 0, 0])})
    before = spots(store)
    call(store, "cad_combine_parts", first="plate", second="peg-3", way="cut", copies=True)
    full = 100 * 100 * 4
    assert volume(store, "plate-cut") == pytest.approx(full - 8 * 6 * 4 * 4, rel=1e-6)
    assert [i.id for i in store.load_assembly().instances] == ["plate"]

    # Every hole follows the peg, and a copy of the project knows them all.
    call(store, "cad_set_dimensions", part_id="peg", values={"length": mm(10)})
    assert volume(store, "plate-cut") == pytest.approx(full - 8 * 10 * 4 * 4, rel=1e-6)
    workspace = Workspace(store.root.parent)
    copy = workspace.open(copy_project(workspace, store.id).project.id)
    assert mechanical_design_hash(copy) == mechanical_design_hash(store)

    call(store, "cad_take_apart", instance_id="plate", second="peg-3")
    after = spots(store)
    assert len(before) == 8 and after.keys() == before.keys()
    assert all(after[name] == pytest.approx(before[name], abs=1e-3) for name in before)


def test_joining_all_copies_needs_all_of_them_to_touch(store: ProjectStore) -> None:
    far = {"count": 2, "step": mm([60, 0, 0])}
    call(store, "assembly_repeat_part", instance_id="peg", row=far)
    with pytest.raises(ForgeError, match="don't touch"):
        call(store, "cad_combine_parts", first="plate", second="peg", way="join", copies=True)
    call(store, "assembly_remove", kind="instance", id="peg-2")
    call(store, "assembly_repeat_part", instance_id="peg", row={"count": 4, "step": mm([-20, 0, 0])})
    call(store, "cad_combine_parts", first="plate", second="peg", way="join", copies=True)
    assert volume(store, "plate-joined") == pytest.approx(100 * 100 * 4 + 4 * 6 * 4 * 16, rel=1e-6)
    with pytest.raises(ForgeError, match="two parts only"):
        call(store, "cad_combine_parts", first="plate", second="peg", way="overlap", copies=True)


def test_undoing_a_take_apart_takes_only_what_was_in_it(store: ProjectStore) -> None:
    call(store, "assembly_repeat_part", instance_id="peg", circle={"count": 4, "centre": mm([0, 0, 0])})
    call(store, "cad_combine_parts", first="plate", second="peg", way="cut", copies=True)
    cut = volume(store, "plate-cut")
    call(store, "assembly_add_part", id="other", part_id="peg", transform={"translation": mm([12, 12, -8])})
    out = call(store, "cad_take_apart", instance_id="plate", second="peg")
    assert len(out["also"]) == 3
    again = {"first": "plate", "second": out["second"], "way": "cut"}
    with pytest.raises(ForgeError, match="plate: no other instance"):
        call(store, "cad_combine_parts", **again, copies=["plate"])
    call(store, "cad_combine_parts", **again, copies=out["also"])
    assert volume(store, "plate-cut") == pytest.approx(cut)
    assert [i.id for i in store.load_assembly().instances] == ["plate", "other"]
