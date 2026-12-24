"""Making one part out of two, taking them apart, and working on edges."""

from math import pi
from pathlib import Path
from typing import Any

import pytest
from forge_core.errors import Conflict, ValidationFailed
from forge_core.store import ProjectStore, Workspace
from forge_core.units import q
from forge_core.workflow import start_by_hand
from forge_tools import ToolContext, call_tool
from forge_tools.copies import copy_project
from forge_tools.mechanical import mechanical_design_hash
from forge_tools.printing import current_parts


@pytest.fixture
def store(tmp_path: Path) -> ProjectStore:
    made = Workspace(tmp_path / "projects").create("Combine")
    start_by_hand(made, "mechanical", q("500 mm"))
    return made


def call(store: ProjectStore, tool: str, /, **args: Any) -> dict[str, Any]:
    return call_tool(tool, args, ToolContext(Workspace(store.root.parent), store.id, actor="user"))


def mm(value: float) -> dict[str, Any]:
    return {"value": value, "unit": "mm"}


def at(x: float, y: float, z: float, turn: list[float] | None = None) -> dict[str, Any]:
    return {"translation": {"value": [x, y, z], "unit": "mm"}, "rotation": turn or [1, 0, 0, 0]}


def add(store: ProjectStore, name: str, where: dict[str, Any], generator: str, **sizes: Any) -> None:
    sizes = {k: mm(v) if isinstance(v, int | float) else v for k, v in sizes.items()}
    call(store, "cad_create_part", part_id=name, name=name.title(), generator=generator, parameters=sizes)
    call(store, "assembly_add_part", id=name, part_id=name, transform=where)


def block(store: ProjectStore, name: str, where: dict[str, Any], x: float, y: float, z: float) -> None:
    add(store, name, where, "box", length=x, width=y, height=z)


def volume(store: ProjectStore, part_id: str) -> float:
    return call(store, "cad_get_part", part_id=part_id)["report"]["volume"]["value"]


def places(store: ProjectStore) -> dict[str, str]:
    return {i.id: i.part_id for i in store.load_assembly().instances}


def test_joining_and_taking_apart(store: ProjectStore) -> None:
    block(store, "foot", at(100, 0, 0), 40, 20, 5)
    block(store, "post", at(100, 0, 3), 10, 10, 30)  # 2 mm of it are inside the foot
    before = store.load_assembly()
    out = call(store, "cad_combine_parts", first="foot", second="post", way="join", name="Stand")
    assert out["part"]["id"] == "foot-joined" and out["part"]["name"] == "Stand"
    full = 40 * 20 * 5 + 10 * 10 * 28
    assert volume(store, "foot-joined") == pytest.approx(full, rel=1e-6)
    assert places(store) == {"foot": "foot-joined"}
    assert [p.id for p in current_parts(store)] == ["foot-joined"]  # nobody prints the shapes

    call(store, "cad_take_apart", instance_id="foot")
    assert places(store) == {"foot": "foot", "post": "post"}
    assert store.load_assembly().instances[1].transform.translation.value == pytest.approx([100, 0, 3])
    assert {p.id for p in current_parts(store)} == {"foot", "post"}
    assert before.instances[0] == store.load_assembly().instances[0]
    again = call(store, "cad_combine_parts", first="foot", second="post", way="join")
    assert again["part"]["id"] == "foot-joined"  # no pile of old parts


def test_a_turned_part_is_cut_out_where_it_lies(store: ProjectStore) -> None:
    half = 2**-0.5
    block(store, "wall", at(0, 0, 0), 30, 30, 10)
    # A rod along x, through the middle of the wall.
    add(store, "rod", at(-50, 0, 5, [half, 0, half, 0]), "cylinder", diameter=6, height=100)
    call(store, "cad_combine_parts", first="wall", second="rod", way="cut")
    assert volume(store, "wall-cut") == pytest.approx(30 * 30 * 10 - pi * 9 * 30, rel=1e-5)
    call(store, "cad_take_apart", instance_id="wall", second="rod")
    rod = store.load_assembly().instances[1]
    assert rod.id == "rod" and rod.transform.translation.value == pytest.approx([-50, 0, 5], abs=1e-6)
    assert rod.transform.rotation == pytest.approx([half, 0, half, 0], abs=1e-6)


def test_a_pocket_with_room_for_a_part_that_stays(store: ProjectStore) -> None:
    block(store, "holder", at(0, 0, 0), 60, 60, 20)
    block(store, "motor", at(0, 0, 10), 20, 30, 40)
    args = {"first": "holder", "second": "motor", "way": "cut", "keep": True, "gap": mm(0.5)}
    call(store, "cad_combine_parts", **args)
    assert volume(store, "holder-cut") == pytest.approx(60 * 60 * 20 - 21 * 31 * 10.5, rel=1e-6)
    assert places(store) == {"holder": "holder-cut", "motor": "motor"}
    assert call(store, "assembly_check_interference")["report"]["interferences"] == []
    call(store, "cad_take_apart", instance_id="holder")
    assert places(store) == {"holder": "holder", "motor": "motor"}


def test_what_both_share(store: ProjectStore) -> None:
    block(store, "a", at(0, 0, 0), 20, 20, 20)
    block(store, "b", at(15, 0, 0), 20, 20, 20)
    call(store, "cad_combine_parts", first="a", second="b", way="overlap")
    assert volume(store, "a-overlap") == pytest.approx(5 * 20 * 20)


def test_combined_parts_follow_their_shapes(store: ProjectStore) -> None:
    block(store, "foot", at(0, 0, 0), 40, 20, 5)
    block(store, "post", at(0, 0, 5), 10, 10, 30)
    add(store, "hole", at(0, 0, -1), "cylinder", diameter=4, height=60)
    call(store, "cad_combine_parts", first="foot", second="post", way="join")
    call(store, "cad_combine_parts", first="foot", second="hole", way="cut")
    top = "foot-joined-cut"
    assert volume(store, top) == pytest.approx(4000 + 3000 - pi * 4 * 35, rel=1e-5)
    before = mechanical_design_hash(store)

    call(store, "cad_set_dimensions", part_id="post", values={"height": mm(20)})
    assert volume(store, top) == pytest.approx(4000 + 2000 - pi * 4 * 25, rel=1e-5)
    assert mechanical_design_hash(store) != before
    call(store, "cad_set_dimensions", part_id="hole", values={"diameter": mm(6)})
    assert volume(store, top) == pytest.approx(4000 + 2000 - pi * 9 * 25, rel=1e-5)
    drilled = {"point": {"value": [15, 0, 5], "unit": "mm"}, "diameter": mm(3)}
    call(store, "cad_drill_hole", part_id=top, **drilled)
    call(store, "cad_set_dimensions", part_id="foot", values={"length": mm(50)})
    size = 50 * 20 * 5 + 2000 - pi * 9 * 25 - pi * 1.5**2 * 5  # the drilled hole is still there
    assert volume(store, top) == pytest.approx(size, rel=1e-5)


def test_a_change_that_breaks_a_combined_part_is_refused(store: ProjectStore) -> None:
    block(store, "foot", at(0, 0, 0), 40, 20, 5)
    block(store, "post", at(0, 0, 5), 10, 10, 30)
    call(store, "cad_combine_parts", first="foot", second="post", way="join")
    with pytest.raises((Conflict, ValidationFailed), match="don't touch"):
        call(store, "cad_set_dimensions", part_id="foot", values={"height": mm(4)})
    assert volume(store, "foot") == pytest.approx(4000)
    assert volume(store, "foot-joined") == pytest.approx(7000)
    why = call(store, "cad_get_dimensions", part_id="foot-joined")["fixed"]
    assert "Foot (foot) and Post (post)" in why
    assert call(store, "cad_get_dimensions", part_id="post")["used"] == 1


def test_what_makes_no_sense_is_refused(store: ProjectStore) -> None:
    block(store, "a", at(0, 0, 0), 20, 20, 20)
    block(store, "b", at(50, 0, 0), 20, 20, 20)
    block(store, "big", at(0, 0, -10), 100, 100, 100)
    add(store, "screw", at(0, 0, 0), "cap_screw", size="M3", length=10)

    def refused(match: str, **args: Any) -> None:
        with pytest.raises(ValidationFailed, match=match):
            call(store, "cad_combine_parts", **args)

    refused("don't touch", first="a", second="b", way="join")
    refused("don't overlap", first="a", second="b", way="cut")
    refused("nothing would be left", first="a", second="b", way="overlap")
    refused("nothing would be left", first="a", second="big", way="cut")
    refused("two different", first="a", second="a", way="cut")
    refused("bought part", first="screw", second="a", way="cut")
    refused("bought part", first="a", second="screw", way="join")
    refused("only for cutting", first="a", second="big", way="join", keep=True)
    call(store, "assembly_add_joint", id="turn", kind="revolute", parent="a", child="b", axis=[0, 0, 1])
    refused("turn hold on to B", first="big", second="b", way="join")
    with pytest.raises(ValidationFailed, match="isn't made of two"):
        call(store, "cad_take_apart", instance_id="a")
    assert set(places(store)) == {"a", "b", "big", "screw"}


def test_a_joint_stays_with_the_first_part(store: ProjectStore) -> None:
    block(store, "base", at(0, 0, 0), 20, 20, 20)
    block(store, "arm", at(0, 0, 20), 50, 10, 5)
    block(store, "grip", at(20, 0, 20), 10, 10, 20)
    call(store, "assembly_add_joint", id="turn", kind="revolute", parent="base", child="arm", axis=[0, 0, 1])
    call(store, "assembly_add_joint", id="hold", kind="fixed", parent="arm", child="grip")
    call(store, "cad_combine_parts", first="arm", second="grip", way="join")
    assembly = store.load_assembly()
    assert [j.id for j in assembly.joints] == ["turn"] and places(store)["arm"] == "arm-joined"


def test_a_copy_of_the_project_still_follows(store: ProjectStore) -> None:
    block(store, "foot", at(0, 0, 0), 40, 20, 5)
    block(store, "post", at(0, 0, 5), 10, 10, 30)
    call(store, "cad_combine_parts", first="foot", second="post", way="join")
    workspace = Workspace(store.root.parent)
    copy = workspace.open(copy_project(workspace, store.id).project.id)
    assert mechanical_design_hash(copy) == mechanical_design_hash(store)
    start_by_hand(copy, "mechanical", q("500 mm"))
    call(copy, "cad_set_dimensions", part_id="post", values={"height": mm(10)})
    assert volume(copy, "foot-joined") == pytest.approx(5000)
    assert volume(store, "foot-joined") == pytest.approx(7000)


# --- Edges ---


def test_the_joint_between_them_comes_back(store: ProjectStore) -> None:
    block(store, "foot", at(0, 0, 0), 40, 20, 5)
    block(store, "post", at(0, 0, 3), 10, 10, 30)
    call(store, "assembly_add_joint", id="glue", kind="fixed", parent="foot", child="post")
    before = store.load_assembly()
    for second in (None, "post", "pole"):
        call(store, "cad_combine_parts", first="foot", second="post", way="join")
        assert not store.load_assembly().joints
        call(store, "cad_take_apart", instance_id="foot", second=second)
        after = store.load_assembly()
        assert [(j.id, j.parent, j.child) for j in after.joints] == [("glue", "foot", second or "post")]
        if second != "pole":
            assert after.joints == before.joints


def edges(which: str, size: float, kind: str = "round") -> dict[str, object]:
    return {"which": which, "size": mm(size), "kind": kind}


CORNER = 1 - pi / 4  # what rounding takes from a square corner, for a radius of 1


def test_rounding_and_making_it_sharp_again(store: ProjectStore) -> None:
    block(store, "a", at(0, 0, 0), 30, 20, 10)
    before = mechanical_design_hash(store)
    call(store, "cad_work_edges", part_id="a", edges=[edges("upright", 3)])
    assert volume(store, "a") == pytest.approx(6000 - 4 * CORNER * 9 * 10, rel=1e-6)
    assert mechanical_design_hash(store) != before
    call(store, "cad_work_edges", part_id="a", edges=[edges("bottom", 1, "bevel")])
    # Four prisms, which share a pyramid at each corner.
    assert volume(store, "a") == pytest.approx(6000 - 0.5 * 100 + 4 / 3, rel=1e-6)
    call(store, "cad_work_edges", part_id="a", edges=[])
    assert volume(store, "a") == pytest.approx(6000)
    assert mechanical_design_hash(store) == before


def test_they_follow_the_dimensions_and_come_before_holes(store: ProjectStore) -> None:
    block(store, "a", at(0, 0, 0), 30, 20, 10)
    call(store, "cad_drill_hole", part_id="a", point={"value": [0, 0, 10], "unit": "mm"}, diameter=mm(4))
    call(store, "cad_work_edges", part_id="a", edges=[edges("upright", 3), edges("top", 1)])
    call(store, "cad_set_dimensions", part_id="a", values={"length": mm(60)})
    lost = 4 * CORNER * 9 * 10 + pi * 4 * 10
    around = 2 * (54 + 14) + 2 * pi * 3  # the top edge, now one line around
    assert volume(store, "a") == pytest.approx(12000 - lost - around * CORNER, abs=1)
    with pytest.raises(ValidationFailed, match="no room for 3 mm at its upright edges"):
        call(store, "cad_set_dimensions", part_id="a", values={"width": mm(5)})
    assert volume(store, "a") == pytest.approx(12000 - lost - around * CORNER, abs=1)


def test_a_cylinder_has_no_edge_where_its_surface_closes(store: ProjectStore) -> None:
    add(store, "a", at(0, 0, 0), "cylinder", diameter=20, height=10)
    call(store, "cad_work_edges", part_id="a", edges=[edges("all", 2)])
    # Pappus: the area that is lost at a corner, times the way that its centre goes around.
    way = 2 * pi * (10 - 2 + 2 / (6 * CORNER))
    assert volume(store, "a") == pytest.approx(pi * 1000 - 2 * way * CORNER * 4, rel=1e-6)
    with pytest.raises(ValidationFailed, match="no sharp upright edges"):
        call(store, "cad_work_edges", part_id="a", edges=[edges("upright", 2)])


def test_too_large_names_a_size_that_works(store: ProjectStore) -> None:
    block(store, "a", at(0, 0, 0), 30, 20, 10)
    with pytest.raises(ValidationFailed, match=r"no room for 8 mm at its edges; 4.8 mm works"):
        call(store, "cad_work_edges", part_id="a", edges=[edges("all", 8)])
    add(store, "s", at(0, 0, 0), "cap_screw", size="M3", length=10)
    with pytest.raises(ValidationFailed, match="bought"):
        call(store, "cad_work_edges", part_id="s", edges=[edges("all", 1)])
    for bad in ([edges("all", 1), edges("all", 2)], [edges("all", 0)]):
        with pytest.raises(ValidationFailed):
            call(store, "cad_work_edges", part_id="a", edges=bad)
