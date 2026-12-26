"""Loose things on a table and on a lift, against formulas."""

from typing import Any

import numpy as np
import pytest
from forge_core.schemas import Assembly, Inertia, Joint, Part, PartInstance
from forge_core.units import QuantityVec3, q
from forge_physics.live import LiveJoints
from forge_physics.mjcf import GRAVITY
from forge_physics.things import STEP, Thing, Things, thing_channels
from pydantic import ValidationError

PLATE = np.array([[x, y, z] for x in (-50, 50) for y in (-50, 50) for z in (0, 10)], float)  # mm


def block(**more: Any) -> Thing:
    given = {"id": "block", "width": q(20, "mm"), "mass": q(100, "g"), "x": q(200, "mm"), "y": q(0, "mm")}
    return Thing.model_validate(given | more)


def beside_a_lift(*things: Thing, axis: tuple[float, float, float] = (0, 0, 1)) -> Things:
    """A plate of 0.5 kg that slides up, 0 to 10 mm above the table, with things around it."""
    part = Part(
        id="plate", name="plate", mass=q(0.5, "kg"), center_of_mass=QuantityVec3.of(0, 0, 5, "mm"),
        inertia=Inertia(ixx=1e-3, iyy=1e-3, izz=1e-3),
    )  # fmt: skip
    assembly = Assembly(
        instances=[PartInstance(id="plate", part_id="plate")],
        joints=[
            Joint(
                id="lift",
                kind="prismatic",
                child="plate",
                axis=list(axis),
                origin=QuantityVec3.of(0, 0, 0, "mm"),
            )
        ],
    )
    joints = LiveJoints(assembly, {"plate": part})
    return Things(things, assembly, joints.mech, {"plate": [PLATE]}, joints.rotors, 0.0)


def wait(world: Things, seconds: float) -> None:
    for _ in range(round(seconds / 0.0025)):
        world.on([0.0], [0.0], np.zeros(1), 0.0025)


def test_a_thing_on_the_table_stays_and_pushes_nothing() -> None:
    world = beside_a_lift(block())
    wait(world, 0.5)
    assert world.row()[:3] == pytest.approx([0.2, 0, 0.01], abs=2e-4)
    assert abs(world.push[0]) < 1e-9
    assert len(world.row()) == len(thing_channels(world.things)) == 7


def test_a_lift_feels_the_weight_of_what_lies_on_it() -> None:
    world = beside_a_lift(block(x=q(0, "mm"), above=q(10, "mm")))
    held = np.array([0.6 * GRAVITY])  # the motor holds the plate and the block
    felt = [float(world.on([0.0], [0.0], held, 0.0025)[0]) for _ in range(200)]
    assert np.mean(felt[100:]) == pytest.approx(-0.1 * GRAVITY, rel=0.03)


@pytest.mark.parametrize("grip", [0.2, 0.5])
def test_a_pushed_block_slides_as_far_as_friction_lets_it(grip: float) -> None:
    world = beside_a_lift(block(grip=grip, height=q(6, "mm")))
    wait(world, 0.1)
    world.data.qvel[world.count] = 0.8
    wait(world, 0.8)
    assert world.row()[0] - 0.2 == pytest.approx(0.8**2 / (2 * grip * GRAVITY), rel=0.05)


def test_a_falling_ball_takes_its_time_and_jumps_no_higher() -> None:
    world = beside_a_lift(block(shape="ball", above=q(100, "mm")))
    heights = []
    for _ in range(400):
        world.on([0.0], [0.0], np.zeros(1), STEP)
        heights.append(world.row()[2] - 0.01)
    landed = next(n for n, h in enumerate(heights) if h < 1e-4) * STEP
    assert landed == pytest.approx((2 * 0.1 / GRAVITY) ** 0.5, rel=0.02)
    assert max(heights[round(landed / STEP) :]) < 0.1


def test_things_go_back_and_say_where_they_were() -> None:
    world = beside_a_lift(block(shape="can", height=q(40, "mm")), block(id="up", above=q(50, "mm")))
    first = world.row()
    wait(world, 0.4)
    can, up = world.facts(np.array([first, world.row()]))
    assert not can.lifted and can.highest == pytest.approx(0, abs=1e-3)
    assert up.highest == pytest.approx(0.05, abs=1e-4) and up.end[2] == pytest.approx(0.04, abs=2e-3)
    assert up.lifted  # it lies on the can
    world.restart()
    assert world.row() == first


def test_a_thing_inside_a_part_is_named() -> None:
    assert beside_a_lift(block()).inside([0.0]) == []
    said = beside_a_lift(block(x=q(0, "mm"))).inside([0.0])
    assert len(said) == 1 and said[0].startswith("block begins ") and "inside plate" in said[0]


def test_impossible_things_are_refused() -> None:
    for wrong in (
        {"width": q(1, "mm")},
        {"mass": q(60, "kg")},
        {"above": q(-1, "mm")},
        {"turned": q(1, "mm")},
    ):
        with pytest.raises(ValidationError):
            block(**wrong)


@pytest.mark.parametrize(("grams", "holds"), [(150, True), (250, False)])
def test_two_jaws_hold_what_friction_can_carry(grams: float, holds: bool) -> None:
    """With 2 N and a friction coefficient of 0.5 on both sides, that is 2 N, or 204 g."""
    parts = {
        name: Part(
            id=name, name=name, mass=q(0.1, "kg"), center_of_mass=QuantityVec3.of(0, 0, 0, "mm"),
            inertia=Inertia(ixx=1e-4, iyy=1e-4, izz=1e-4),
        )
        for name in ("wall", "jaw")
    }  # fmt: skip
    assembly = Assembly(
        instances=[PartInstance(id=name, part_id=name) for name in parts],
        joints=[
            Joint(id="ground", kind="fixed", child="wall"),
            Joint(id="close", kind="prismatic", parent="wall", child="jaw", axis=[-1, 0, 0]),
        ],
    )
    joints = LiveJoints(assembly, parts)
    side = np.array([[x, y, z] for x in (-10, 0) for y in (-30, 30) for z in (50, 150)], float)
    pieces = {"wall": [side], "jaw": [side + [30, 0, 0]]}
    thing = block(x=q(10, "mm"), above=q(90, "mm"), mass=q(grams, "g"))
    world = Things([thing], assembly, joints.mech, pieces, joints.rotors, 0.0)
    x, v = 0.0, 0.0
    for _ in range(200):
        push = float(world.on([x], [v], np.array([2.0]), 0.0025)[0])
        v += (2.0 + push) / 0.1 * 0.0025
        x += v * 0.0025
    fallen = 0.1 - world.row()[2]
    assert fallen < 0.002 if holds else fallen > 0.02
