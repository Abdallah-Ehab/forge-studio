"""A lid with hooks on an open box: the shapes that are made, and the hooks that are refused."""

from typing import Any

import numpy as np
import pytest
from build123d import Align, Axis, Box, Location
from build123d.topology import Shape
from forge_core.errors import ValidationFailed
from forge_mechanical.fastening import Fastening
from forge_mechanical.geometry import mm_vector, placed, rotation_matrix
from forge_mechanical.snaps import (
    SnapMaterial,
    allowed_strain,
    check_snaps,
    not_checked,
    shape_snaps,
    shortest_arm,
    snap_strain,
    snaps_for,
)
from pydantic import ValidationError

LOW = (Align.CENTER, Align.CENTER, Align.MIN)
PLA = SnapMaterial("PLA", min_wall=1.0, yield_strain=2.9, source="a data sheet")


def mm(value: float) -> dict[str, Any]:
    return {"value": value, "unit": "mm"}


def at(*xyz: float) -> dict[str, Any]:
    return {"value": list(xyz), "unit": "mm"}


def tray(width: float = 40, wall: float = 2.4) -> Shape:
    inside = Box(width - 2 * wall, 30 - 2 * wall, 30, align=LOW).moved(Location((0, 0, wall)))
    return Box(width, 30, 20, align=LOW) - inside  # pyright: ignore[reportReturnType]


def scene(**more: Any) -> tuple[dict[str, Shape], dict[str, np.ndarray]]:
    lid = np.eye(4)
    lid[2, 3] = 20
    return {"lid": Box(40, 30, 2, align=LOW), "tray": tray(), **more}, {"lid": lid, "tray": np.eye(4)}


def snap(**more: Any) -> Fastening:
    points = more.pop("points", [at(16, 0, 20), at(-16, 0, 20)])
    sizes = {"toward": [[1, 0, 0], [-1, 0, 0]], "arm_length": mm(12), "arm_thickness": mm(1.2)} | more
    return Fastening.model_validate(
        {"id": "s", "method": "snap_fit", "instances": ["lid", "tray"], "points": points, "snap": sizes}
    )


def failed(
    f: Fastening, shapes: dict, poses: dict, material: SnapMaterial | None = PLA, **others: Shape
) -> str:
    made = snaps_for(f, shapes, poses)
    cut = {name: shape_snaps(shape, made[name]) for name, shape in shapes.items()}
    return " | ".join(
        f"{c.name}: {c.message}" for c in check_snaps(f, cut, poses, others, material) if not c.passed
    )


def test_the_formula() -> None:
    # 1.5 * 1.2 * 0.8 / 12^2 = 1 %, and 70 % of 60 % of 2.9 % is allowed
    assert snap_strain(12, 1.2, 0.8) == pytest.approx(1.0)
    assert allowed_strain(PLA, opened_often=True) == pytest.approx(1.218)
    assert allowed_strain(PLA, opened_often=False) == pytest.approx(2.03)
    assert snap_strain(shortest_arm(1.2, 0.8, 1.218), 1.2, 0.8) == pytest.approx(1.218)
    assert allowed_strain(SnapMaterial("TPU"), True) is None


def test_hooks_and_slots_are_made_and_fit() -> None:
    f, (shapes, poses) = snap(), scene()
    assert failed(f, shapes, poses) == ""
    made = snaps_for(f, shapes, poses)
    lid, base = (shape_snaps(shapes[n], made[n]) for n in ("lid", "tray"))
    box = lid.bounding_box()
    assert box.min.Z == pytest.approx(-(12 + 0.4 + 1.3 * 3**0.5), abs=0.001)
    assert box.size.X == pytest.approx(40)
    assert len(lid.solids()) == len(base.solids()) == 1
    # Each slot: 9 mm wide, through a wall of 2.4 mm, from 0.2 above the flat side to 0.5 below the slope.
    cut = sum(s.volume for s in shapes["tray"].solids()) - sum(s.volume for s in base.solids())
    assert cut == pytest.approx(2 * 9 * 2.4 * (1.1 + 0.8 * 3**0.5), rel=1e-3)
    common = placed(lid, poses["lid"]) & base
    assert not common or sum(s.volume for s in common.solids()) < 0.001
    # The noses are behind the wall: lifting the lid is not possible.
    lifted = poses["lid"].copy()
    lifted[2, 3] += 1
    held = placed(lid, lifted) & base
    assert sum(s.volume for s in held.solids()) == pytest.approx(9.50, abs=0.02)


@pytest.mark.parametrize(
    ("change", "why"),
    [
        ({"arm_length": mm(10)}, "at least 10.9 mm"),
        ({"arm_thickness": mm(0.8)}, "PLA needs at least 1 mm"),
        ({"catch": mm(0.5)}, "nose still holds"),
        ({"catch": mm(2.6), "arm_length": mm(11), "opened_often": False}, "stays inside the wall"),
        ({"arm_length": mm(17), "points": [at(16, 0, 20)], "toward": [[1, 0, 0]]}, "enough wall around"),
    ],
)
def test_bad_hooks_are_refused(change: dict[str, Any], why: str) -> None:
    if why == "enough wall around":  # the slot would go through the bottom edge of a wall without a floor
        shapes, poses = scene(tray=Box(2.4, 30, 20, align=LOW).moved(Location((18.8, 0, 0))))
        assert why in failed(snap(**change), shapes, poses)
    else:
        assert why in failed(snap(**change), *scene())


def test_the_arm_needs_room_to_bend() -> None:
    f, (shapes, poses) = snap(), scene()
    near = Box(2, 10, 10, align=LOW).moved(Location((14.4, 0, 5)))  # 0.5 mm behind the arm
    assert "In the way: board" in failed(f, shapes, poses, board=near)
    far = Box(2, 10, 10, align=LOW).moved(Location((13.9, 0, 5)))
    assert failed(f, shapes, poses, board=far) == ""
    rib = Box(1, 10, 10, align=LOW).moved(Location((14.9, 0, -10)))
    assert "In the way: lid" in failed(f, *scene(lid=shapes["lid"] + rib))
    post = Box(1, 10, 15, align=LOW).moved(Location((14.9, 0, 2.4)))
    assert "In the way: tray" in failed(f, *scene(tray=tray() + post))


def test_a_place_without_a_flat_wall_is_explained() -> None:
    for more, why in (
        ({"points": [at(16, 8, 20)], "toward": [[1, 0, 0]]}, "no flat wall there"),
        ({"points": [at(16, 25, 20)], "toward": [[1, 0, 0]]}, "no face there"),
        ({"points": [at(16, 0, 40)], "toward": [[1, 0, 0]]}, "no face there"),
    ):
        with pytest.raises(ValidationFailed, match=why):
            snaps_for(snap(**more), *scene())
    slanted = tray().rotate(Axis.Y, -2)
    with pytest.raises(ValidationFailed, match="slanted"):
        snaps_for(snap(points=[at(16, 0, 20)], toward=[[1, 0, 0]]), *scene(tray=slanted))


def test_hooks_are_fitted_again_on_parts_that_have_them() -> None:
    f, (shapes, poses) = snap(), scene()
    made = snaps_for(f, shapes, poses)
    done = {n: shape_snaps(s, made[n]) for n, s in shapes.items()}
    assert snaps_for(f, done, poses) == made
    # A wider box: the old hooks no longer match, new ones do.
    wide = {"lid": shape_snaps(Box(44, 30, 2, align=LOW), made["lid"]), "tray": tray(44)}
    checks = check_snaps(f, wide, poses, {}, PLA)
    assert any("hook is whole" in c.name and not c.passed for c in checks)
    bare = {"lid": Box(44, 30, 2, align=LOW), "tray": tray(44)}
    assert snaps_for(f, wide, poses) == snaps_for(f, bare, poses)
    assert failed(f, bare, poses) == ""


def test_any_direction() -> None:
    turn = np.eye(4)
    turn[:3, :3] = rotation_matrix([0.5, 0.5, 0.5, 0.5]) @ rotation_matrix([0.9238795, 0.3826834, 0, 0])
    shapes, poses = scene()
    f = snap().model_dump()
    f["points"] = [mm_vector((turn @ [x, 0, 20, 1])[:3]).model_dump() for x in (16, -16)]
    f["direction"] = (turn[:3, :3] @ [0, 0, -1]).tolist()
    f["snap"]["toward"] = [(turn[:3, :3] @ [x, 0, 0]).tolist() for x in (1, -1)]
    assert failed(Fastening.model_validate(f), shapes, {n: turn @ p for n, p in poses.items()}) == ""


def test_what_is_not_known_is_never_passed() -> None:
    f, (shapes, poses) = snap(arm_length=mm(5)), scene()
    made = snaps_for(f, shapes, poses)
    cut = {n: shape_snaps(s, made[n]) for n, s in shapes.items()}
    for material in (None, SnapMaterial("TPU", min_wall=1.0)):
        assert not any("bends" in c.name for c in check_snaps(f, cut, poses, {}, material))
        assert "isn't known. They stretch 5.76 %" in " ".join(not_checked(f, material, None))
    said = " ".join(not_checked(snap(), PLA, True))
    assert "stand up" in said and "0.61 %" in said and "may break" in said
    assert "lie down" in " ".join(not_checked(snap(), PLA, False))
    assert "less" in " ".join(not_checked(snap(arm_length=mm(16)), PLA, True))


def test_incomplete_input() -> None:
    good = snap().model_dump()
    for change, why in (
        ({"snap": None}, "size of the hooks"),
        ({"instances": ["a", "b", "c"]}, "joins two parts"),
        ({"direction": [1, 0, 0]}, "right angle"),
        ({"snap": good["snap"] | {"toward": [[1, 0, 0]] * 3}}, "one for every point"),
    ):
        with pytest.raises(ValidationError, match=why):
            Fastening.model_validate(good | change)
