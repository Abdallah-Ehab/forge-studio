"""Hollowing out a part, and its mirror image."""

from pathlib import Path
from typing import Any

import numpy as np
import pytest
from build123d.topology import Shape
from forge_core.errors import ForgeError, ValidationFailed
from forge_core.store import ProjectStore, Workspace
from forge_mechanical.geometry import placed, to_matrix
from forge_tools import ToolContext, call_tool
from forge_tools.mechanical import part_shape

# A foot, an upright and a hook that points to +x and +y: its left and right are not alike.
HOOK = """
from build123d import Box, Pos
def build(length: float = 40):
    body = Pos(length / 2, 0, 2) * Box(length, 20, 4) + Pos(2, 0, 15) * Box(4, 20, 30)
    return body + Pos(8, 6, 28) * Box(12, 4, 4)
"""


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ProjectStore:
    from forge_core.units import q
    from forge_core.workflow import start_by_hand

    monkeypatch.setenv("FORGE_CONFIG_DIR", str(tmp_path / "config"))
    made = Workspace(tmp_path / "projects").create("Shapes")
    start_by_hand(made, "mechanical", q(300, "mm"))
    return made


def call(store: ProjectStore, tool: str, **args: Any) -> dict[str, Any]:
    return call_tool(tool, args, ToolContext(Workspace(store.root.parent), store.id, actor="user"))


def mm(value: Any) -> dict[str, Any]:
    return {"value": value, "unit": "mm"}


def block(store: ProjectStore, generator: str = "box") -> None:
    sizes = {"length": 60, "width": 40, "height": 30} if generator == "box" else {}
    sized = {k: mm(v) for k, v in sizes.items()}
    call(store, "cad_create_part", part_id="a", name="Block", generator=generator, parameters=sized)
    call(store, "assembly_add_part", id="a", part_id="a")


def volume(shape: Shape) -> float:
    return sum(s.volume for s in shape.solids())


def in_place(store: ProjectStore, instance_id: str) -> Shape:
    i = next(i for i in store.load_assembly().instances if i.id == instance_id)
    return placed(part_shape(store, i.part_id), to_matrix(i.transform))


def ends(shape: Shape) -> list[float]:
    box = shape.bounding_box()
    return [round(float(v), 3) + 0.0 for v in (*box.min, *box.max)]


# --- Hollow --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("sides", "inside"),
    [([], 56 * 36 * 26), (["+z"], 56 * 36 * 28), (["+z", "-z"], 56 * 36 * 30), (["-x", "+y"], 58 * 38 * 26)],
)
def test_only_the_walls_are_left(store: ProjectStore, sides: list[str], inside: float) -> None:
    block(store)
    before = ends(part_shape(store, "a"))
    out = call(store, "cad_hollow_part", part_id="a", hollow={"wall": mm(2), "open": sides})
    shape = part_shape(store, "a")
    assert volume(shape) == pytest.approx(60 * 40 * 30 - inside, rel=1e-6)
    assert ends(shape) == before
    assert out["mass"]["value"] == pytest.approx(store.load_part("a").mass.m_as("g"))  # pyright: ignore


def test_it_follows_the_sizes_and_can_be_filled_again(store: ProjectStore) -> None:
    block(store)
    call(store, "cad_hollow_part", part_id="a", hollow={"wall": mm(2), "open": ["+z"]})
    call(store, "cad_update_part", part_id="a", parameters={"length": mm(100)})
    assert volume(part_shape(store, "a")) == pytest.approx(100 * 40 * 30 - 96 * 36 * 28, rel=1e-6)
    hole = call(store, "cad_drill_hole", part_id="a", point=mm([50, 0, 15]), diameter=mm(6))
    assert volume(part_shape(store, "a")) == pytest.approx(
        100 * 40 * 30 - 96 * 36 * 28 - np.pi * 9 * 2, rel=1e-4
    )  # through one wall only
    call(store, "cad_fill_hole", part_id="a", hole_id=hole["hole_id"])
    call(store, "cad_hollow_part", part_id="a", hollow=None)
    assert volume(part_shape(store, "a")) == pytest.approx(100 * 40 * 30, rel=1e-6)


def test_rounded_edges_go_round_the_inside_too(store: ProjectStore) -> None:
    block(store)
    edges = [{"kind": "round", "which": "upright", "size": mm(6)}]
    call(store, "cad_work_edges", part_id="a", edges=edges)
    call(store, "cad_hollow_part", part_id="a", hollow={"wall": mm(2), "open": ["+z"]})
    corners = 4 - np.pi  # of a square with a side of one radius
    expected = (60 * 40 - corners * 36) * 30 - (56 * 36 - corners * 16) * 28
    assert volume(part_shape(store, "a")) == pytest.approx(expected, rel=1e-5)


def test_what_cannot_be_hollow_is_said_and_changes_nothing(store: ProjectStore) -> None:
    block(store)
    before = volume(part_shape(store, "a"))
    for hollow, words in (
        ({"wall": mm(20)}, "with walls of 20 mm; 12 mm works"),
        ({"wall": mm(0.1)}, "from 0.4"),
        ({"wall": mm(2), "open": ["+z", "+z"]}, "only once"),
    ):
        with pytest.raises(ForgeError, match=words):
            call(store, "cad_hollow_part", part_id="a", hollow=hollow)
    assert volume(part_shape(store, "a")) == before
    call(
        store,
        "cad_create_part",
        part_id="ball",
        name="Ball",
        script="from build123d import Sphere\ndef build():\n    return Sphere(10)",
    )
    with pytest.raises(ValidationFailed, match="no flat face at the right"):
        call(store, "cad_hollow_part", part_id="ball", hollow={"wall": mm(2), "open": ["+x"]})


# --- Mirror --------------------------------------------------------------------------------------


def hook(store: ProjectStore, **transform: Any) -> None:
    call(store, "cad_create_part", part_id="hook", name="Hook", script=HOOK)
    call(store, "assembly_add_part", id="hook", part_id="hook", transform=transform)


@pytest.mark.parametrize("across", ["x", "y", "z"])
@pytest.mark.parametrize("turn", [[1, 0, 0, 0], [0.5, 0.5, 0.5, 0.5], [0.9238795325, 0, 0, 0.3826834324]])
def test_it_is_the_mirror_image(store: ProjectStore, across: str, turn: list[float]) -> None:
    from build123d import Plane, mirror

    hook(store, translation=mm([50, 60, 70]), rotation=turn)
    out = call(store, "assembly_mirror_part", instance_id="hook", across=across)
    assert out["new_part"] and out["at"]["value"] == 0
    planes = {"x": Plane.YZ, "y": Plane.XZ, "z": Plane.XY}
    expected = mirror(in_place(store, "hook"), about=planes[across])  # pyright: ignore[reportArgumentType]
    made = in_place(store, out["instance_id"])
    common: Any = made & expected
    assert ends(made) == pytest.approx(ends(expected), abs=0.01)
    assert volume(common) == pytest.approx(volume(expected), rel=1e-4)


def test_a_symmetrical_part_is_used_again(store: ProjectStore) -> None:
    block(store, "l_bracket")
    call(store, "assembly_move_part", instance_id="a", transform={"translation": mm([30, 60, 0])})
    out = call(store, "assembly_mirror_part", instance_id="a", across="x", at=mm(-10))
    assert not out["new_part"] and out["part_id"] == "a"
    old, new = ends(in_place(store, "a")), ends(in_place(store, out["instance_id"]))
    assert new == pytest.approx([-20 - old[3], old[1], old[2], -20 - old[0], old[4], old[5]], abs=0.01)


def test_the_mirror_stands_beside_a_part_in_the_middle(store: ProjectStore) -> None:
    hook(store, translation=mm([-10, 0, 0]))
    out = call(store, "assembly_mirror_part", instance_id="hook")
    assert out["at"]["value"] == 35  # it ends at 30
    assert ends(in_place(store, out["instance_id"]))[0] == pytest.approx(40)


def test_holes_walls_and_sizes_come_along(store: ProjectStore) -> None:
    hook(store, translation=mm([10, 0, 0]))
    call(store, "cad_drill_hole", part_id="hook", point=mm([30, 5, 4]), diameter=mm(5))
    call(store, "cad_hollow_part", part_id="hook", hollow={"wall": mm(1), "open": ["-x"]})
    out = call(store, "assembly_mirror_part", instance_id="hook")
    twin = out["part_id"]
    assert volume(part_shape(store, twin)) == pytest.approx(volume(part_shape(store, "hook")), rel=1e-4)
    assert store.load_part(twin).hollow.open == ["+x"]  # pyright: ignore[reportOptionalMemberAccess]
    call(store, "cad_update_part", part_id=twin, parameters={"length": mm(60)})
    assert ends(part_shape(store, twin))[0] == pytest.approx(-60)
    again = call(store, "assembly_mirror_part", instance_id=out["instance_id"])
    assert not store.load_part(again["part_id"]).mirrored  # the mirror image of a mirror image
    assert ends(part_shape(store, again["part_id"]))[3] == pytest.approx(60)


def test_combined_parts_are_refused(store: ProjectStore) -> None:
    hook(store)
    call(store, "cad_write_on_part", instance_id="hook", point=mm([20, 0, 4]), text="R", size=mm(5))
    with pytest.raises(ValidationFailed, match="Mirror it before"):
        call(store, "assembly_mirror_part", instance_id="hook")


# --- What a review found -------------------------------------------------------------------------


@pytest.mark.parametrize("which", ["top", "all"])
def test_a_rounded_box_really_is_open(store: ProjectStore, which: str) -> None:
    from build123d import Axis, Vector

    block(store)
    call(store, "cad_work_edges", part_id="a", edges=[{"kind": "round", "which": which, "size": mm(3)}])
    call(store, "cad_hollow_part", part_id="a", hollow={"wall": mm(2), "open": ["+z"]})
    line = part_shape(store, "a").intersect(Axis(Vector(1, 1, 0), Vector(0, 0, 1)))
    heights = sorted(round(v.Z, 3) for e in line.edges() for v in e.vertices())  # pyright: ignore
    assert heights == [0, 2]


@pytest.mark.parametrize("generator", ["tray", "tube"])
def test_a_part_that_is_thin_already_stays(store: ProjectStore, generator: str) -> None:
    block(store, generator)
    with pytest.raises(ValidationFailed, match="can't be hollowed"):
        call(store, "cad_hollow_part", part_id="a", hollow={"wall": mm(1.5)})


def test_letters_come_after_hollowing(store: ProjectStore) -> None:
    block(store)
    call(store, "cad_write_on_part", instance_id="a", point=mm([0, 0, 30]), text="Sam")
    with pytest.raises(ValidationFailed, match="before you write on it"):
        call(
            store,
            "cad_hollow_part",
            part_id=store.load_assembly().instances[0].part_id,
            hollow={"wall": mm(2)},
        )


@pytest.mark.parametrize("raised", [False, True])
def test_letters_stay_on_top_of_a_hollow_box_that_grows(store: ProjectStore, raised: bool) -> None:
    block(store)
    call(store, "cad_hollow_part", part_id="a", hollow={"wall": mm(2)})
    call(store, "cad_write_on_part", instance_id="a", point=mm([0, 0, 30]), text="Lamp", raised=raised)
    call(store, "cad_update_part", part_id="a", parameters={"height": mm(90)})
    made = store.load_part(store.load_assembly().instances[0].part_id).combined
    assert made and made.place.translation.m_as("mm")[2] == pytest.approx(89.8 if raised else 89.2)


@pytest.mark.parametrize("depth", [None, 6])
def test_a_small_hole_goes_to_the_other_side_too(store: ProjectStore, depth: float | None) -> None:
    from build123d import Plane, mirror

    sizes = {"length": mm(250), "width": mm(200), "height": mm(10)}
    call(store, "cad_create_part", part_id="a", name="A", generator="box", parameters=sizes)
    call(store, "assembly_add_part", id="a", part_id="a", transform={"translation": mm([200, 0, 0])})
    deep = {"depth": mm(depth)} if depth else {}
    call(store, "cad_drill_hole", part_id="a", point=mm([100, 70, 10]), diameter=mm(2.5), **deep)
    out = call(store, "assembly_mirror_part", instance_id="a")
    assert out["new_part"] is (depth is not None)  # right through, it is the same after it is turned over
    body: Any = in_place(store, "a")
    common = mirror(body, about=Plane.YZ) & in_place(store, out["instance_id"])
    assert volume(common) == pytest.approx(volume(body), abs=0.1)


def test_mirrored_again_after_undo_it_is_the_same_part(store: ProjectStore) -> None:
    hook(store)
    call(store, "cad_drill_hole", part_id="hook", point=mm([30, 5, 4]), diameter=mm(5))
    made = [call(store, "assembly_mirror_part", instance_id="hook")]
    call(store, "assembly_remove", kind="instance", id=made[0]["instance_id"])
    made.append(call(store, "assembly_mirror_part", instance_id="hook"))
    assert made[0] == made[1]
    assert len(store.list_parts()) == 2
    assert call(store, "assembly_mirror_part", instance_id="hook")["part_id"] == "hook-mirrored-2"


def test_a_version_of_a_mirrored_part_is_mirrored(store: ProjectStore) -> None:
    hook(store)
    twin = call(store, "assembly_mirror_part", instance_id="hook")["part_id"]
    longer = {"id": "long", "title": "Long", "script": HOOK.replace("40", "50")}
    shorter = {"id": "short", "title": "Short", "parameters": {"length": mm(30)}}
    offer = call(store, "cad_offer_variants", part_id=twin, variants=[longer, shorter])["offer"]
    call(store, "cad_pick_variant", part_id=twin, offer_id=offer["id"], variant_id="long")
    assert ends(part_shape(store, twin))[0] == pytest.approx(-50)


# --- What the last review found --------------------------------------------------------------------


def test_the_shoulder_of_a_jar_gets_no_hole(store: ProjectStore) -> None:
    block(store, "jar")
    before = volume(part_shape(store, "a"))
    with pytest.raises(ValidationFailed, match="hollow"):
        call(store, "cad_hollow_part", part_id="a", hollow={"wall": mm(1.5), "open": ["+z"]})
    assert volume(part_shape(store, "a")) == pytest.approx(before)


def test_a_shape_that_takes_too_long_is_given_up(
    store: ProjectStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    from time import monotonic

    monkeypatch.setattr("forge_mechanical.hollow.LONGEST_S", 3)
    block(store, "gt2_pulley")
    began = monotonic()
    with pytest.raises(ValidationFailed, match="too complicated"):
        call(store, "cad_hollow_part", part_id="a", hollow={"wall": mm(1.5), "open": ["+z"]})
    assert monotonic() - began < 8


def test_a_mirrored_part_that_another_is_made_of_is_left_alone(store: ProjectStore) -> None:
    hook(store)
    first = call(store, "assembly_mirror_part", instance_id="hook")
    pad = {"length": mm(10), "width": mm(10), "height": mm(10)}
    call(store, "cad_create_part", part_id="pad", name="Pad", generator="box", parameters=pad)
    call(store, "assembly_add_part", id="pad", part_id="pad", transform={"translation": mm([-44, 0, 0])})
    call(store, "cad_combine_parts", first=first["instance_id"], second="pad", way="join")
    assert call(store, "assembly_mirror_part", instance_id="hook")["part_id"] == "hook-mirrored-2"


def test_letters_do_not_fall_into_the_box(store: ProjectStore) -> None:
    block(store)
    call(store, "cad_hollow_part", part_id="a", hollow={"wall": mm(2)})
    call(store, "cad_write_on_part", instance_id="a", point=mm([0, 0, 30]), text="I", raised=True)
    call(store, "cad_update_part", part_id="a", parameters={"height": mm(45)})
    with pytest.raises(ForgeError, match="letters would be gone"):
        call(store, "cad_hollow_part", part_id="a", hollow={"wall": mm(2), "open": ["+z"]})
    call(store, "cad_hollow_part", part_id="a", hollow=None)  # solid again: the top is where it was
    made = store.load_part(store.load_assembly().instances[0].part_id).combined
    assert made and made.place.translation.m_as("mm")[2] == pytest.approx(44.8)
