import numpy as np
import pytest
from build123d import Box, Cone, Cylinder, Pos, fillet
from forge_core.errors import ValidationFailed
from forge_mechanical.spot import surface_spot


def _block():
    """30 x 20 x 10 mm, open on top with a 2 mm floor, a 4 mm hole in the floor and one rounded edge."""
    body = Box(30, 20, 10) - Pos(0, 0, 2) * Box(24, 14, 10) - Pos(5, 0, 0) * Cylinder(2, 20)
    edge = max(body.edges(), key=lambda e: e.center().X + e.center().Y - abs(e.center().Z))
    return fillet(edge, 1.5)


@pytest.mark.parametrize(
    ("at", "kind", "text", "normal"),
    [
        ((-15, 0, 0), "flat", "flat face, 3 mm of material behind it", (-1, 0, 0)),
        ((-12, 0, 0), "flat", "flat face, 3 mm of material behind it", (1, 0, 0)),  # from inside
        ((-5, 0, -3), "flat", "flat face, 2 mm of material behind it", (0, 0, 1)),
        ((3, 0, -4), "hole", "hole, 4 mm wide and 2 mm long", (1, 0, 0)),
        ((15 - 1.5 + 1.5 / 2**0.5, 10 - 1.5 + 1.5 / 2**0.5, 0), "rounded_edge",
         "rounded outside corner, radius 1.5 mm", (2**-0.5, 2**-0.5, 0)),
    ],
)  # fmt: skip
def test_what_is_there(at: tuple, kind: str, text: str, normal: tuple) -> None:
    found = surface_spot(_block(), np.array(at))
    assert (found.kind, found.text) == (kind, text)
    assert found.normal == pytest.approx(normal, abs=1e-6)


def test_round_and_curved() -> None:
    shaft = surface_spot(Cylinder(4, 20), np.array([4, 0, 3]))
    assert (shaft.kind, shaft.text, shaft.diameter) == ("round", "round outside, 8 mm wide and 20 mm long", 8)
    assert surface_spot(Cone(5, 2, 10), np.array([3.5, 0, 0])).kind == "curved"


def test_a_point_from_the_browser_is_slightly_off_and_one_in_the_air_is_refused() -> None:
    assert surface_spot(Cylinder(4, 20), np.array([3.96, 0, 0])).point == pytest.approx([4, 0, 0])
    with pytest.raises(ValidationFailed, match="no surface at this point; the nearest is 3"):
        surface_spot(Box(10, 10, 10), np.array([8, 0, 0]))
