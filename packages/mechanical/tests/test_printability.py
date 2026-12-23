import numpy as np
import pytest
from build123d import Box, Cylinder, Location, Rot, Shell, Sphere
from forge_mechanical.printability import (
    mesh_from_triangles,
    print_mesh,
    resting_positions,
    suggest,
    thinnest_wall,
)
from forge_mechanical.stdlib import box, l_bracket, plate, tube

BED = (200.0, 200.0, 180.0)


def _wall(shape) -> float:
    wall = thinnest_wall(print_mesh(shape))
    assert wall is not None
    return wall.thickness


def _best(shape, bed=BED, overhang=45.0):
    mesh = print_mesh(shape)
    positions = resting_positions(mesh, overhang, bed)
    return suggest(mesh, positions), positions[0]


def test_volume_and_size_come_from_the_mesh() -> None:
    mesh = print_mesh(l_bracket(40, 30, 25, 4))
    assert mesh.volume == pytest.approx(l_bracket(40, 30, 25, 4).volume, rel=1e-3)
    assert mesh.size == pytest.approx([40, 30, 25], abs=1e-3)


def test_a_missing_triangle_or_side_is_a_gap() -> None:
    mesh = print_mesh(tube(10, 5, 10))
    assert mesh.open_edges == 0
    assert mesh_from_triangles(mesh.corners[1:]).open_edges == 3
    assert mesh_from_triangles(np.roll(mesh.corners, 1, axis=1)).open_edges == 0
    flipped = mesh.corners.copy()
    flipped[0] = flipped[0][::-1]  # a triangle that faces the wrong way
    assert mesh_from_triangles(flipped).open_edges > 0
    assert print_mesh(Shell(Box(10, 10, 10).faces()[1:])).open_edges == 4


@pytest.mark.parametrize(
    ("shape", "expected"),
    [
        (plate(80, 60, 0.6), 0.6),
        (tube(20, 17, 30), 1.5),
        (box(20, 20, 20), 20),  # farther than the first, short look
        (Box(30, 30, 10) - Location((0, 0, 4)) * Box(20, 20, 8), 5),  # the floor and sides of a pocket
        (Box(30, 30, 10) - Location((14.2 - 2, 0, 0)) * Cylinder(2, 10), 0.8),  # a hole close to a side
        (Cylinder(1, 20), 2),  # a thin pin is as weak as a thin wall
    ],
)
def test_thinnest_wall(shape, expected: float) -> None:
    assert _wall(shape) == pytest.approx(expected, abs=0.05)


def test_the_wall_between_crossing_holes_is_found_in_the_middle() -> None:
    block = Box(60, 60, 20) - Location((0, 0, 3.5)) * Rot(90, 0, 0) * Cylinder(3, 60)
    block -= Location((0, 0, -3.3)) * Rot(0, 90, 0) * Cylinder(3, 60)
    assert _wall(block) == pytest.approx(0.8, abs=0.08)


def test_sharp_edges_are_not_walls() -> None:
    wedge = Box(20, 20, 20) - Location((0, 0, 0)) * Rot(0, 45, 0) * Location((15, 0, 0)) * Box(30, 40, 60)
    assert _wall(wedge) > 5


def test_fits_lying_down_but_not_standing() -> None:
    best, drawn = _best(box(20, 20, 190))
    assert drawn.fits is False and best.fits and best.height == pytest.approx(20)
    best, _ = _best(box(300, 20, 20))
    assert best.fits is False
    # Longer than a side of the bed, but not than its diagonal.
    best, _ = _best(box(250, 10, 10))
    assert best.fits and 30 < best.turn < 60
    assert _best(box(210, 100, 5), (100.0, 220.0, 50.0))[0].turn == 90
    assert _best(box(20, 20, 20), None)[0].fits is None


def test_overhangs_decide_which_side_is_down() -> None:
    table = Location((0, 0, 20)) * Box(60, 60, 4) + Location((0, 0, 9)) * Box(8, 8, 18)
    best, drawn = _best(table)
    assert drawn.overhang == pytest.approx(60 * 60 - 8 * 8, rel=1e-3)
    assert best.overhang == 0 and best.contact == pytest.approx(3600) and best.down[2] == 1
    assert _best(box(20, 20, 20))[1].overhang == 0
    assert _best(Sphere(10))[0].contact < 1


def test_the_overhang_limit_counts() -> None:
    """A roof that leans 60 deg from the vertical needs support at 45, but not at 70."""
    leaning = Rot(0, 60, 0) * Box(4, 20, 40)
    mesh = print_mesh(leaning)
    assert resting_positions(mesh, 45, None)[0].overhang > 700
    assert resting_positions(mesh, 70, None)[0].overhang < 100
