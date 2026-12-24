"""Writing on faces: measured on the solids, and read from where a person would stand."""

from pathlib import Path
from typing import Any

import numpy as np
import pytest
from build123d import Box, Location
from forge_core.errors import ForgeError
from forge_core.store import ProjectStore, Workspace
from forge_core.units import q
from forge_core.workflow import start_by_hand
from forge_mechanical.geometry import mm_vector, placed, to_matrix
from forge_tools import ToolContext, call_tool
from forge_tools.mechanical import part_shape


def mm(value: Any) -> dict[str, Any]:
    return {"value": value, "unit": "mm"}


def call(store: ProjectStore, tool: str, /, **args: Any) -> dict[str, Any]:
    return call_tool(tool, args, ToolContext(Workspace(store.root.parent), store.id, actor="user"))


@pytest.fixture
def store(tmp_path: Path) -> ProjectStore:
    made = Workspace(tmp_path / "projects").create("Write")
    start_by_hand(made, "mechanical", q("500 mm"))
    sizes = {"length": mm(60), "width": mm(30), "height": mm(20)}
    call(made, "cad_create_part", part_id="block", name="Block", generator="box", parameters=sizes)
    call(made, "assembly_add_part", id="block", part_id="block")
    return made


def volume(store: ProjectStore, part_id: str) -> float:
    return sum(s.volume for s in part_shape(store, part_id).solids())


def write(store: ProjectStore, point: Any, text: Any = "Lamp", **more: Any) -> dict[str, Any]:
    return call(store, "cad_write_on_part", instance_id="block", point=mm(point), text=text, **more)


@pytest.mark.parametrize("raised", [False, True])
def test_letters_go_in_or_stand_out(store: ProjectStore, raised: bool) -> None:
    before = store.load_assembly()
    out = write(store, [0, 0, 20], depth=mm(1.5), raised=raised)
    letters = volume(store, out["letters"]) * 1.5 / 1.7  # 0.2 mm of them are on the other side of the face
    change = letters if raised else -letters
    assert volume(store, out["part_id"]) - 60 * 30 * 20 == pytest.approx(change, rel=1e-3)
    box = part_shape(store, out["part_id"]).bounding_box()
    assert box.max.Z == pytest.approx(21.5 if raised else 20, abs=1e-3)
    [written] = store.load_assembly().instances
    assert store.load_part(written.part_id).name == "Block"

    # What was written can be changed, and taken away again.
    call(store, "cad_set_dimensions", part_id=out["letters"], values={"text": "I"})
    shorter = volume(store, out["part_id"])
    assert abs(shorter - 36000) < 0.5 * letters
    second = out["letters_instance"]
    call(store, "cad_take_apart", instance_id="block", second=second)
    call(store, "assembly_remove", kind="instance", id=second)
    assert store.load_assembly() == before


FACES = [  # a point on each side, where the text goes to, and which way is up
    ([0, 0, 20], [1, 0, 0], [0, 1, 0]), ([0, 0, 0], [-1, 0, 0], [0, 1, 0]),
    ([0, -15, 10], [1, 0, 0], [0, 0, 1]), ([0, 15, 10], [-1, 0, 0], [0, 0, 1]),
    ([30, 0, 10], [0, 1, 0], [0, 0, 1]), ([-30, 0, 10], [0, -1, 0], [0, 0, 1]),
]  # fmt: skip


@pytest.mark.parametrize(("point", "along", "up"), FACES)
@pytest.mark.parametrize("lying", [False, True])
def test_it_reads_from_outside(
    store: ProjectStore, point: list[float], along: list[float], up: list[float], lying: bool
) -> None:
    """An L has its foot at the bottom right, whichever side it is on, and however the part lies."""
    if lying:  # turned by 90 degrees around x, and moved: the point stays the same place in the room
        turned = [0.7071067811865476, 0.7071067811865476, 0, 0]
        sizes = {"length": mm(60), "width": mm(20), "height": mm(30)}
        call(store, "cad_set_dimensions", part_id="block", values=sizes)
        move = {"translation": mm([0, 15, 10]), "rotation": turned}
        call(store, "assembly_move_part", instance_id="block", transform=move)
    home = to_matrix(store.load_assembly().instances[0].transform)
    inside = np.linalg.inv(home) @ np.array([*point, 1.0])
    out = write(store, list(mm_vector(inside[:3].round(6)).value), "L", size=mm(10))
    a, u = np.array(along), np.array(up)
    n = np.cross(a, u)
    shape = placed(part_shape(store, out["part_id"]), home)

    def cut(right: float, high: float) -> bool:
        x, y, z = np.array(point) + a * right + u * high - n * 0.4
        probe = Location((x, y, z)) * Box(0.1, 0.1, 0.1)
        common = shape & probe
        return not common or sum(s.volume for s in common.solids()) < 5e-4

    letter = part_shape(store, out["letters"]).bounding_box()
    right, top = letter.max.X - 0.3, letter.max.Y - 0.5
    assert cut(right, letter.min.Y + 0.5) and cut(letter.min.X + 0.5, top)
    assert not cut(right, top) and not cut(right, 0)


def test_a_turned_text(store: ProjectStore) -> None:
    out = write(store, [0, 0, 20], "Lamp", raised=True, turn={"value": 90, "unit": "deg"}, size=mm(6))
    above = part_shape(store, out["part_id"]) & Location((0, 0, 21)) * Box(200, 200, 2 - 1e-3)
    size = above.bounding_box().size
    assert size.Y > 2 * size.X


def test_what_does_not_work_is_said_and_changes_nothing(store: ProjectStore) -> None:
    before = store.load_assembly(), len(store.list_parts())
    for match, point, args in (
        ("doesn't fit", [0, 0, 20], {"text": "A very long sentence"}),
        ("doesn't fit", [25, 0, 20], {}),
        ("20.0 mm thick", [0, 0, 20], {"depth": mm(19.8)}),
        ("no letters for", [0, 0, 20], {"text": "مرحبا"}),
        ("no surface", [0, 0, 25], {}),
        ("0.2 to 50", [0, 0, 20], {"depth": mm(0)}),
        ("2 to 200", [0, 0, 20], {"size": mm(1)}),
    ):
        with pytest.raises(ForgeError, match=match):
            write(store, point, **args)
        assert (store.load_assembly(), len(store.list_parts())) == before
    call(store, "cad_create_part", part_id="ball", name="Ball", generator="ball")
    call(store, "assembly_add_part", id="ball", part_id="ball")
    with pytest.raises(ForgeError, match="flat face"):
        call(store, "cad_write_on_part", instance_id="ball", point=mm([10, 0, 10]), text="x")


@pytest.mark.parametrize("raised", [False, True])
def test_letters_stay_on_their_face(store: ProjectStore, raised: bool) -> None:
    """The face moves out or in, and the text gets longer."""
    out = write(store, [0, 0, 20], "Hi", depth=mm(2), raised=raised)
    letters = volume(store, out["letters"]) * 2 / 2.2
    for height in (25, 8):
        call(store, "cad_set_dimensions", part_id="block", values={"height": mm(height)})
        change = letters if raised else -letters
        assert volume(store, out["part_id"]) - 1800 * height == pytest.approx(change, rel=1e-3)
        shape = part_shape(store, out["part_id"])
        assert len(shape.solids()) == 1 and len(shape.shells()) == 1  # nothing is hollow
        assert shape.bounding_box().max.Z == pytest.approx(height + (2 if raised else 0), abs=1e-3)
    before = store.list_parts()
    with pytest.raises(ForgeError, match="doesn't fit"):
        call(store, "cad_set_dimensions", part_id=out["letters"], values={"text": "A very long text"})
    if not raised:
        with pytest.raises(ForgeError, match="hollow or ends"):
            call(store, "cad_set_dimensions", part_id="block", values={"height": mm(2.2)})
    assert store.list_parts() == before


def test_letters_over_a_hollow(store: ProjectStore) -> None:
    script = "from build123d import Box, Pos\ndef build():\n    return Pos(0, 0, 2.5) * Box(100, 30, 5) - "
    script += "Pos(25, 0, 1.95) * Box(50, 26, 4.3)"  # 0.9 mm are left on the right
    call(store, "cad_create_part", part_id="lid", name="Lid", script=script)
    call(store, "assembly_add_part", id="lid", part_id="lid")
    args = {"instance_id": "lid", "point": mm([-10, 0, 5]), "text": "HHHH", "size": mm(10)}
    with pytest.raises(ForgeError, match="hollow or ends"):
        call(store, "cad_write_on_part", **args, depth=mm(0.8))
    call(store, "cad_write_on_part", **args, depth=mm(0.4))


def test_undoing_a_take_apart_keeps_the_letters_on_their_face(store: ProjectStore) -> None:
    out = write(store, [0, 0, 20], "Hi")
    second = out["letters_instance"]
    call(store, "cad_take_apart", instance_id="block", second=second)
    again = call(store, "cad_combine_parts", first="block", second=second, way="cut", written=True)
    call(store, "cad_set_dimensions", part_id="block", values={"height": mm(30)})
    assert volume(store, again["part"]["id"]) < 1800 * 30 - 1
    with pytest.raises(ForgeError, match="only be cut out or joined"):
        call(store, "cad_combine_parts", first="block", second=second, way="overlap", written=True)
