"""The lesson in 3D: each step is measured on the user's own parts."""

from pathlib import Path
from typing import Any

import pytest
from forge_core.errors import ValidationFailed
from forge_core.store import ProjectStore, Workspace
from forge_core.units import q
from forge_core.workflow import start_by_hand
from forge_tools import ToolContext, call_tool


@pytest.fixture
def store(tmp_path: Path) -> ProjectStore:
    workspace = Workspace(tmp_path / "projects")
    nobody = ToolContext(workspace, None, actor="user")
    made = call_tool("lesson_start", {"lesson_id": "box-with-lid"}, nobody)
    found = workspace.open(made["project"]["id"])
    start_by_hand(found, "mechanical", q(300, "mm"))
    return found


def call(store: ProjectStore, tool: str, **args: Any) -> dict[str, Any]:
    return call_tool(tool, args, ToolContext(Workspace(store.root.parent), store.id, actor="user"))


def check(store: ProjectStore, done: int, says: str | None = None) -> None:
    out = call(store, "lesson_check", check=True)
    assert out["done"] == done, out["missing"]
    assert (says is None and out["missing"] is None) or (says and says in out["missing"])


def mm(value: Any) -> dict[str, Any]:
    return {"value": value, "unit": "mm"}


def add(store: ProjectStore, name: str, generator: str, at: list[float], **sizes: float) -> None:
    sized = {k: mm(v) for k, v in sizes.items()}
    call(store, "cad_create_part", part_id=name, name=name.title(), generator=generator, parameters=sized)
    call(store, "assembly_add_part", id=name, part_id=name, transform={"translation": mm(at)})


def turn(store: ProjectStore, y: float, low: float, high: float, axis: list[float], **more: Any) -> None:
    limits = {"lower": {"value": low, "unit": "deg"}, "upper": {"value": high, "unit": "deg"}}
    joint = {"id": "hinge", "kind": "revolute", "parent": "box", "child": "lid", "axis": axis, **more}
    call(store, "assembly_add_joint", origin=mm([0, y, 25]), limits=limits, **joint)


def test_the_whole_lesson(store: ProjectStore) -> None:
    check(store, 0, "no tray")
    add(store, "box", "tray", [0, 0, 0])
    check(store, 1)
    check(store, 1, "2 mm thick")
    call(store, "cad_update_part", part_id="box", parameters={"wall": mm(3)})
    check(store, 2)
    check(store, 2, "no second part")
    add(store, "lid", "box", [110, 0, 0], length=100, width=70, height=3)
    check(store, 2, "0 mm above the table, and the top of the box is at 25 mm")
    call(store, "assembly_move_part", instance_id="lid", transform={"translation": mm([110, 0, 25])})
    check(store, 2, "isn't over the box")
    call(store, "assembly_move_part", instance_id="lid", transform={"translation": mm([0, 0, 25])})
    check(store, 3)
    check(store, 3, "doesn't turn")
    for y, low, high, axis, says in (
        (35, 0, 110, [1, 0, 0], "turns into the box"),
        (0, -110, 0, [1, 0, 0], "turns into the box"),
        (35, -30, 0, [1, 0, 0], "only 30 degrees"),
        (35, -110, 0, [0, 0, 1], "upright"),
    ):
        turn(store, y, low, high, axis)
        check(store, 3, says)
        call(store, "assembly_remove", kind="joint", id="hinge")
    turn(store, 35, 0, 110, [-1, 0, 0])
    check(store, 4)
    check(store, 4, "Nothing is written")
    call(store, "cad_write_on_part", instance_id="lid", point=mm([0, 0, 3]), text="Sam")
    check(store, 5)
    assert call(store, "lesson_check")["learned"]


def test_a_lid_that_carries_the_box_counts_too(store: ProjectStore) -> None:
    """Which of the two is said to move is only a way of looking at it."""
    add(store, "box", "tray", [0, 0, 0], wall=3)
    add(store, "lid", "box", [0, 0, 25], length=100, width=70, height=3)
    for done in (1, 2, 3):
        check(store, done)
    turn(store, 35, 0, 110, [1, 0, 0], parent="lid", child="box")
    check(store, 4)


def test_the_size_of_the_lid_is_told(store: ProjectStore) -> None:
    add(store, "box", "tray", [0, 0, 0], wall=3)
    add(store, "lid", "box", [0, 0, 25], length=60, width=70, height=3)
    for done in (1, 2):
        check(store, done)
    check(store, 2, "Lid is 60 x 70 mm, and the box is 100 x 70 mm")


def test_other_tools_say_no(store: ProjectStore) -> None:
    with pytest.raises(ValidationFailed, match="only a hint"):
        call(store, "lesson_show")
