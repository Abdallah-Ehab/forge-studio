import numpy as np
import pytest
from build123d import Box, Cylinder, Pos, Rot
from build123d.topology import Shape
from forge_core.errors import ValidationFailed
from forge_mechanical.printability import print_mesh
from forge_mechanical.spot import faces_at
from forge_mechanical.strength import (
    Bending,
    Elastic,
    Push,
    at_points,
    bend,
    blow,
    face_region,
    grid_of,
    highest,
    surface_view,
)

PLASTIC = Elastic(2300, 0.35)


def solve(shape: Shape, held: object, at: object, force: object, elements: int = 6000) -> Bending:
    grid = grid_of(print_mesh(shape), elements)
    spacing = float(grid.cell.min()) / 3

    def region(point: object) -> object:
        return face_region(faces_at(shape, np.array(point, dtype=float))[0], spacing)

    push = Push(region(at), np.array(force, dtype=float))  # type: ignore[arg-type]
    return bend(grid, [region(held)], [push], PLASTIC)  # type: ignore[list-item]


def peak(b: Bending) -> float:
    return highest(b.von_mises, b.judged)[0]


@pytest.mark.parametrize("elements", [300, 6000])
def test_a_beam_bends_as_the_formula_says(elements: int) -> None:
    b = solve(Box(100, 10, 5), (-50, 0, 0), (50, 0, 0), (0, 0, -5), elements)
    inertia = 10 * 5**3 / 12
    assert np.abs(b.moved).max() == pytest.approx(5 * 100**3 / (3 * 2300 * inertia), rel=0.03)
    assert peak(b) == pytest.approx(5 * 100 * 2.5 / inertia, rel=0.1)
    assert b.reaction == pytest.approx([0, 0, 5], abs=1e-3)  # in balance


def test_a_falling_weight_bends_a_beam_as_the_formula_says() -> None:
    b = solve(Box(100, 10, 5), (-50, 0, 0), (50, 0, 0), (0, 0, -5))
    still = 5 * 100**3 / (3 * 2300 * 10 * 5**3 / 12)
    assert b.gave[0] == pytest.approx(still, rel=0.03)
    assert blow(still, 0) == 2  # let go right above it
    # At the lowest point the energy of the fall is in the spring.
    lowest = blow(still, 50) * still
    assert 5 * (50 + lowest) == pytest.approx(5 / still * lowest**2 / 2)
    assert blow(b.gave[0], 50) == pytest.approx(blow(still, 50), rel=0.02)


def test_a_slanted_beam_is_about_the_same() -> None:
    turn = Rot(0, 30, 20)

    def turned(*v: float) -> tuple[float, ...]:
        return tuple((turn * Pos(*v)).position)

    b = solve(turn * Box(100, 10, 5), turned(-50, 0, 0), turned(50, 0, 0), turned(0, 0, -5))
    assert np.linalg.norm(b.moved, axis=1).max() == pytest.approx(6.96, rel=0.12)
    assert 12 * 0.85 < peak(b) < 12 * 1.4


def test_a_round_rod() -> None:
    b = solve(Cylinder(4, 80), (0, 0, -40), (0, 0, 40), (10, 0, 0))
    inertia = np.pi * 4**4 / 4
    assert np.abs(b.moved).max() == pytest.approx(10 * 80**3 / (3 * 2300 * inertia), rel=0.05)
    assert peak(b) == pytest.approx(10 * 80 * 4 / inertia, rel=0.12)


def test_a_hole_makes_a_peak() -> None:
    b = solve(Box(120, 40, 4) - Cylinder(5, 10), (-60, 0, 0), (60, 0, 0), (1600, 0, 0), 20_000)
    # Peterson: 2.42 times the mean stress beside a hole of a quarter of the width
    assert peak(b) == pytest.approx(1600 / (30 * 4) * 2.42, rel=0.15)
    _, node = highest(b.von_mises, b.judged)
    x, y, _ = b.nodes[node]
    assert abs(x) < 3 and 4 < abs(y) < 7  # beside the hole, across the pull


def test_the_pull_between_layers() -> None:
    b = solve(Box(10, 10, 60), (0, 0, -30), (0, 0, 30), (0, 0, 1000))
    middle = np.abs(b.nodes[:, 2]) < 10
    assert b.pull(np.array([0, 0, 1]))[middle] == pytest.approx(10, rel=0.02)
    assert b.pull(np.array([1, 0, 0]))[middle].max() < 0.5
    pressed = solve(Box(10, 10, 60), (0, 0, -30), (0, 0, 30), (0, 0, -1000))
    assert pressed.pull(np.array([0, 0, 1]))[middle].max() == 0


def test_the_boxes_hold_the_right_amount_of_material() -> None:
    for shape in (Rot(10, 20, 30) * Box(30, 20, 4), Cylinder(10, 30) - Cylinder(7, 40)):
        mesh = print_mesh(shape)
        grid = grid_of(mesh, 5000)
        assert grid.filled.sum() * grid.cell.prod() == pytest.approx(mesh.volume, rel=0.03)


def test_what_cannot_be_calculated_is_refused() -> None:
    bar = Box(50, 10, 5)
    with pytest.raises(ValidationFailed, match="held"):
        solve(bar, (-25, 0, 0), (-25, 0, 0), (0, 0, -5))
    two = Pos(-20, 0, 0) * Box(10, 10, 10) + Pos(20, 0, 0) * Box(10, 10, 10)
    with pytest.raises(ValidationFailed, match="loose"):
        solve(two, (-25, 0, 0), (25, 0, 0), (0, 0, -5))


def test_the_picture_follows_the_bend() -> None:
    shape = Box(100, 10, 5)
    b = solve(shape, (-50, 0, 0), (50, 0, 0), (0, 0, -5))
    points, triangles = surface_view(print_mesh(shape), 4)
    corners = points[triangles]
    assert np.linalg.norm(corners - np.roll(corners, 1, axis=1), axis=2).max() <= 4 + 1e-3
    moved = at_points(b, b.moved, points)
    assert moved[points[:, 0] > 49, 2].mean() == pytest.approx(b.moved[:, 2].min(), rel=0.03)
    assert abs(moved[points[:, 0] < -49]).max() < 0.02


def test_all_faces_of_a_hole_are_found() -> None:
    plate = Box(60, 20, 5) - Pos(-20, 0, 0) * Cylinder(2, 10) - Pos(20, 0, 0) * Cylinder(2, 10)
    faces = faces_at(plate, np.array([-18, 0, 0]))
    assert sum(f.area for f in faces) == pytest.approx(2 * np.pi * 2 * 5, rel=1e-3)
    assert len(faces_at(plate, np.array([0, 0, 2.5]))) == 1
