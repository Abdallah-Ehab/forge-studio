"""A 3 mm lid on a block, joined in every supported way."""

from typing import Any

import numpy as np
import pytest
from build123d import Align, Axis, Box, Cylinder, Location
from build123d.topology import Shape
from forge_core.errors import ValidationFailed
from forge_core.schemas import Params
from forge_core.units import Quantity
from forge_mechanical.fastening import (
    Fastening,
    check_fastening,
    cut_holes,
    frame,
    hardware_for,
    holes_for,
    turn_to,
)
from forge_mechanical.geometry import mm_vector, placed, rotation_matrix
from forge_mechanical.library import generate
from pydantic import ValidationError

LOW = (Align.CENTER, Align.CENTER, Align.MIN)


def mm(value: float) -> dict[str, Any]:
    return {"value": value, "unit": "mm"}


def at(*xyz: float) -> dict[str, Any]:
    return {"value": list(xyz), "unit": "mm"}


def move(x: float, y: float, z: float) -> np.ndarray:
    out = np.eye(4)
    out[:3, 3] = (x, y, z)
    return out


INSERT = {"hole_diameter": mm(4), "length": mm(5.7), "boss_diameter": mm(7), "source": "the package"}
RIVET = {
    "diameter": mm(3.2), "hole_diameter": mm(3.3), "head_diameter": mm(6.5), "grip_min": mm(9),
    "grip_max": mm(13), "source": "the package",
}  # fmt: skip
WAYS: dict[str, dict[str, Any]] = {
    "screw_in_plastic": {"size": "M3", "length": mm(10)},
    "screw_and_insert": {"size": "M3", "length": mm(8), "insert": INSERT},
    "screw_and_nut": {"size": "M3", "length": mm(16)},
    "rivet": {"rivet": RIVET},
}


def scene(block: Shape | None = None, lid_z: float = 10) -> tuple[dict[str, Shape], dict[str, np.ndarray]]:
    shapes: dict[str, Shape] = {
        "lid": Box(30, 30, 3, align=LOW),
        "block": block or Box(30, 30, 10, align=LOW),
    }
    return shapes, {"lid": move(0, 0, lid_z), "block": move(0, 0, 0)}


def join(method: str, point: tuple[float, float, float] = (5, 5, 13), **more: Any) -> Fastening:
    data = {
        "id": "f",
        "method": method,
        "instances": ["lid", "block"],
        "points": [at(*point)],
        **WAYS[method],
        **more,
    }
    return Fastening.model_validate(data)


def failed(
    f: Fastening, shapes: dict[str, Shape], poses: dict[str, np.ndarray], cut: bool = True, **others: Shape
) -> str:
    if cut:
        holes = holes_for(f, shapes, poses)
        shapes = {name: cut_holes(shape, holes[name]) for name, shape in shapes.items()}
    return " | ".join(
        f"{c.name}: {c.message}" for c in check_fastening(f, shapes, poses, others) if not c.passed
    )


@pytest.mark.parametrize("method", WAYS)
def test_every_way_works_and_its_hardware_fits(method: str) -> None:
    f, (shapes, poses) = join(method), scene()
    assert failed(f, shapes, poses) == ""
    assert "hole is wide" in failed(f, shapes, poses, cut=False) or method == "rivet"
    holes = holes_for(f, shapes, poses)
    parts = [placed(cut_holes(s, holes[n]), poses[n]) for n, s in shapes.items()]
    for piece in hardware_for(f, shapes, poses):
        sizes: Params = {
            k: v if isinstance(v, str) else Quantity(value=v, unit="mm") for k, v in piece.parameters.items()
        }
        solid, _ = generate(piece.generator, sizes)
        there = placed(solid, frame(f.points[0], f.direction) @ move(0, 0, piece.at))
        for other in parts:
            common = there & other
            assert not common or sum(s.volume for s in common.solids()) < 0.01, piece.kind
        parts.append(there)


@pytest.mark.parametrize(
    ("change", "why"),
    [
        ({"length": mm(8)}, "needs 6.0 mm. A length of 9.0 to 12.5 mm fits here"),
        ({"length": mm(13)}, "doesn't come out"),
        ({"point": (12.6, 5, 13)}, "enough material around the thread"),
    ],
)
def test_a_wrong_screw_is_refused(change: dict[str, Any], why: str) -> None:
    assert why in failed(join("screw_in_plastic", **change), *scene())


def test_the_other_ways_need_the_right_length_too() -> None:
    assert "need 15.4 mm; the screw has 14 mm" in failed(join("screw_and_nut", length=mm(14)), *scene())
    long = RIVET | {"grip_min": mm(14), "grip_max": mm(17)}
    assert "13.0 mm thick together; this rivet holds 14 to 17" in failed(join("rivet", rivet=long), *scene())
    assert "into the insert" in failed(join("screw_and_insert", length=mm(5)), *scene())
    thin = Box(30, 30, 5, align=LOW)
    shapes, poses = scene(thin, lid_z=5)
    assert "thick enough for the insert" in failed(join("screw_and_insert", point=(5, 5, 8)), shapes, poses)


def test_the_tool_has_to_reach_the_head() -> None:
    f, (shapes, poses) = join("screw_in_plastic"), scene()
    roof = Box(30, 30, 2, align=LOW).moved(Location((0, 0, 30)))
    assert "In the way: roof" in failed(f, shapes, poses, roof=roof)
    beside = Cylinder(3, 20, align=LOW).moved(Location((15, 5, 13)))
    assert failed(f, shapes, poses, beside=beside) == ""


def test_parts_that_do_not_meet_are_explained() -> None:
    f = join("screw_in_plastic")
    with pytest.raises(ValidationFailed, match=r"don't touch there \(1.00 mm\)"):
        holes_for(f, *scene(lid_z=11))
    with pytest.raises(ValidationFailed, match="no material all around"):
        holes_for(join("screw_in_plastic", point=(40, 5, 13)), *scene())
    with pytest.raises(ValidationFailed, match="behind the point"):
        holes_for(join("screw_in_plastic", point=(5, 5, 20)), *scene())
    slanted = Box(60, 60, 3, align=LOW).rotate(Axis.X, 5)
    shapes, poses = scene()
    with pytest.raises(ValidationFailed, match="slanted"):
        holes_for(join("screw_in_plastic", point=(5, 0, 13)), {**shapes, "lid": slanted}, poses)


def test_a_screw_can_go_in_any_direction() -> None:
    for direction in ([0, 0, 1], [1, 0, 0], [0, -1, 0], [0.6, 0, 0.8]):
        assert rotation_matrix(turn_to(direction)) @ [0, 0, -1] == pytest.approx(direction)
        spin = np.eye(4)
        spin[:3, :3] = rotation_matrix(turn_to(direction))
        shapes, poses = scene()
        poses = {name: spin @ pose for name, pose in poses.items()}
        point = mm_vector((spin @ [5, 5, 13, 1])[:3]).model_dump()
        f = join("screw_in_plastic").model_dump() | {"points": [point], "direction": direction}
        assert failed(Fastening.model_validate(f), shapes, poses) == ""


def test_glue_needs_contact_and_a_screw_needs_its_numbers() -> None:
    glue = Fastening.model_validate({"id": "g", "method": "glue", "instances": ["lid", "block"]})
    assert failed(glue, *scene()) == ""
    assert "2.00 mm apart" in failed(glue, *scene(lid_z=12))
    for method, missing in (("rivet", "rivet"), ("screw_and_insert", "insert"), ("screw_and_nut", "size")):
        with pytest.raises(ValidationError, match="package|size and a length"):
            Fastening.model_validate(join(method).model_dump() | {missing: None})
