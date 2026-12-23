import numpy as np
import pytest
from build123d import Box, Cylinder, Pos, Rot
from forge_core.errors import ValidationFailed
from forge_mechanical.splitting import check_cuts, choose_cuts, longest_piece, plan_split, slab

ROOM = (200, 200, 200)


def test_how_long_a_piece_may_be() -> None:
    assert longest_piece((400, 100, 20), "x", (200, 180, 150)) == 200
    assert longest_piece((400, 190, 20), "x", (200, 180, 150)) == 180  # its width needs the 200 mm
    assert longest_piece((400, 190, 190), "x", (200, 180, 150)) is None


@pytest.mark.parametrize(("size", "axis", "count"), [
    ((300, 40, 20), "x", 2), ((30, 30, 500), "z", 3), ((20, 390, 60), "y", 2), ((300, 300, 10), "x", 2),
])  # fmt: skip
def test_the_fewest_cuts(size: tuple, axis: str, count: int) -> None:
    found, cuts = choose_cuts(Box(*size), ROOM)
    assert (found, len(cuts) + 1) == (axis, count)


def test_a_cut_goes_around_a_hole_and_keeps_the_piece_whole() -> None:
    bar = Box(300, 40, 20) - Cylinder(8, 40)
    axis, (at,) = choose_cuts(bar, ROOM)
    assert axis == "x" and 9 < abs(at) <= 50
    # A U on its back: in the middle, only the floor would hold the two walls.
    clip = Box(300, 60, 60) - Pos(0, 0, 10) * Box(320, 40, 60)
    axis, cuts = choose_cuts(clip, ROOM)
    assert axis == "x" and all(
        len(slab(clip, "x", *b).solids()) == 1 for b in ((None, cuts[0]), (cuts[0], None))
    )


def test_pins_have_solid_material_around_them() -> None:
    bar = Box(300, 40, 20) - Pos(4, 12, 0) * Rot(0, 90, 0) * Cylinder(3, 300)
    plan = plan_split(bar, "x", [10], clearance=0.4, wall=1.2)
    assert plan.pins and plan.pins.diameter == 5 and plan.pins.hole == 5.4
    a, b = plan.cuts[0].pins
    assert np.linalg.norm(a - b) > 15 and a[0] == b[0] == 10
    for p in (a, b):
        assert np.linalg.norm(p[1:] - [12, 0]) >= 3 + 2.7 + 1.2 - 0.01  # not next to the hole
    assert plan.cuts[0].area == pytest.approx(800 - np.pi * 9)
    assert plan.bounds == [(None, 10), (10, None)]


def test_thin_walls_get_thinner_pins_or_only_glue() -> None:
    tube = Box(60, 60, 400) - Box(52, 52, 500)
    plan = plan_split(tube, "z", [0], clearance=0.2, wall=0.8)
    assert plan.pins and plan.pins.diameter == 2 and len(plan.cuts[0].pins) == 2
    assert plan_split(Box(60, 60, 400) - Box(57, 57, 500), "z", [0], 0.2, 0.8).pins is None
    assert plan_split(Box(60, 60, 400), "z", [0], 0.2, 0.8, pin=0).pins is None
    with pytest.raises(ValidationFailed, match="isn't room for 6 mm pins"):
        plan_split(tube, "z", [0], 0.2, 0.8, pin=6)


def test_bad_cuts() -> None:
    bar = Box(100, 20, 20)
    for cuts in ([], [60], [-48], [10, 0], [0, 2]):
        with pytest.raises(ValidationFailed):
            check_cuts(bar, "x", cuts)
    legs = Box(100, 60, 60) - Pos(20, 0, 0) * Box(100, 40, 80)
    with pytest.raises(ValidationFailed, match="2 loose bodies"):
        check_cuts(legs, "x", [0])
    with pytest.raises(ValidationFailed, match="more than 6 pieces"):
        choose_cuts(Box(2000, 20, 20), ROOM)
