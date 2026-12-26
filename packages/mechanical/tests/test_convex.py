"""Cutting parts into pieces without hollows."""

import numpy as np
import pytest
from build123d import Box, Cylinder, Pos
from forge_mechanical.convex import convex_pieces


def test_a_shape_without_hollows_stays_whole() -> None:
    pieces, filled = convex_pieces(Box(10, 20, 30))
    assert len(pieces) == 1 and filled == pytest.approx(0, abs=1e-6)
    assert np.ptp(pieces[0], axis=0) == pytest.approx([10, 20, 30])
    # A screw hole doesn't matter.
    assert len(convex_pieces(Box(40, 40, 5) - Cylinder(1.5, 5))[0]) == 1


def test_brackets_come_out_exact() -> None:
    angle = Box(30, 20, 4) + Pos(-13, 0, 10) * Box(4, 20, 24)
    pieces, filled = convex_pieces(angle)
    assert len(pieces) == 2 and filled < 1e-6
    channel = Box(30, 20, 20) - Pos(0, 0, 3) * Box(24, 20, 20)
    pieces, filled = convex_pieces(channel)
    assert len(pieces) == 3 and filled < 1e-6
    # The hollow stays free.
    assert not any((p.min(axis=0) < -1).all() and (p.max(axis=0) > [1, 1, 5]).all() for p in pieces)


def test_a_round_hollow_is_reported_as_filled() -> None:
    _, filled = convex_pieces(Cylinder(20, 30) - Pos(0, 0, 3) * Cylinder(18, 30))
    assert filled > 0.1
