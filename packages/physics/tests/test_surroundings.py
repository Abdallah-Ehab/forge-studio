"""Air, rubbing and warm motors, against formulas."""

from math import radians, sqrt

import numpy as np
import pytest
from forge_core.errors import ValidationFailed
from forge_core.schemas import (
    Actuator,
    Assembly,
    BoundingBox,
    Inertia,
    Joint,
    JointLimits,
    Part,
    PartInstance,
    Transform,
)  # fmt: skip
from forge_core.units import QuantityVec3, q
from forge_parts import get_part
from forge_physics.mjcf import GRAVITY, build_model
from forge_physics.motors import motor_curve
from forge_physics.scenario import Dynamics, Move, Scenario, ScenarioResult, run_scenario
from forge_physics.surroundings import AIR_DENSITY, DRAG, DRY_FRICTION, SHAFT_RADIUS, warming

PLATE = (0.4, 0.002, 0.2)  # m: a sail with its large side towards y


def part(id: str, mass: float, size: tuple[float, float, float] | None, middle: float = 0.0) -> Part:
    box = None
    if size:
        half, at = np.array(size) * 500, np.array([middle * 1000, 0, 0])
        (a, b, c), (d, e, f) = (at - half).tolist(), (at + half).tolist()
        box = BoundingBox(min=QuantityVec3.of(a, b, c, "mm"), max=QuantityVec3.of(d, e, f, "mm"))
    return Part(
        id=id, name=id, mass=q(mass, "kg"), center_of_mass=QuantityVec3.of(middle * 1000, 0, 0, "mm"),
        inertia=Inertia(ixx=1e-3, iyy=1e-3, izz=1e-3), bounding_box=box,
    )  # fmt: skip


def machine(kind: str, axis: list[float], turned: Transform | None = None, **joint: object) -> Assembly:
    return Assembly(
        instances=[
            PartInstance(id="base", part_id="base"),
            PartInstance(id="sail", part_id="sail", transform=turned or Transform()),
        ],
        joints=[
            Joint(id="ground", kind="fixed", child="base"),
            Joint(id="j", kind=kind, parent="base", child="sail", axis=axis, **joint),  # type: ignore[arg-type]
        ],
    )


def load(assembly: Assembly, sail: Part, v: float, wind: tuple[float, float, float] | None = None) -> float:
    parts = {"base": part("base", 1, (1, 1, 1)), "sail": sail}
    mech = build_model(assembly, parts)
    d = Dynamics(assembly, mech, parts, np.array(wind) if wind else None)
    return float(d.at(np.zeros(1), np.array([v]))[1][0])


FULL = 0.5 * AIR_DENSITY * DRAG


def test_drag_grows_with_the_square_of_the_speed() -> None:
    slide, sail = machine("prismatic", [0, 1, 0]), part("sail", 0.1, PLATE)
    for v in (1.0, 2.0, -2.0):
        assert load(slide, sail, v) == pytest.approx(FULL * 0.4 * 0.2 * v * abs(v), rel=1e-9)
    edgewise = machine("prismatic", [1, 0, 0])
    assert load(edgewise, sail, 2) == pytest.approx(FULL * 0.002 * 0.2 * 4, rel=1e-9)


def test_wind_pushes_and_a_part_that_moves_with_it_feels_nothing() -> None:
    slide, sail = machine("prismatic", [0, 1, 0]), part("sail", 0.1, PLATE)
    assert load(slide, sail, 0, (0, 5, 0)) == pytest.approx(-FULL * 0.08 * 25)
    assert load(slide, sail, 5, (0, 5, 0)) == pytest.approx(0, abs=1e-12)
    assert load(slide, sail, 0, (5, 0, 0)) == pytest.approx(0, abs=1e-12)
    assert load(slide, part("sail", 0.1, None), 5) == 0  # no size, no air


def test_a_turned_part_catches_the_wind_with_its_other_side() -> None:
    quarter = Transform(rotation=[sqrt(0.5), 0, 0, sqrt(0.5)])  # around z: its large side looks along x
    slide, sail = machine("prismatic", [1, 0, 0], quarter), part("sail", 0.1, PLATE)
    assert load(slide, sail, 2) == pytest.approx(FULL * 0.08 * 4, rel=1e-9)


def test_a_spinning_blade_is_slowed_most_at_its_tip() -> None:
    blade = machine("revolute", [0, 0, 1])
    sail = part("sail", 0.1, PLATE, middle=0.2)  # from the axis to 0.4 m
    exact = FULL * 0.2 * 10**2 * 0.4**4 / 4  # the integral of r^3 along the blade
    assert load(blade, sail, 10) == pytest.approx(exact, rel=0.07)
    assert load(blade, sail, -10) == pytest.approx(-exact, rel=0.07)


def rub(assembly: Assembly) -> float:
    parts = {"base": part("base", 1, None), "sail": part("sail", 2, None)}
    return float(Dynamics(assembly, build_model(assembly, parts)).friction[0])


def test_a_joint_without_friction_gets_an_estimate() -> None:
    weight = 2 * GRAVITY
    assert rub(machine("revolute", [0, 1, 0])) == pytest.approx(DRY_FRICTION * weight * SHAFT_RADIUS)
    assert rub(machine("prismatic", [0, 1, 0])) == pytest.approx(DRY_FRICTION * weight)
    assert rub(machine("prismatic", [0, 0, 1])) == pytest.approx(0, abs=1e-12)
    slope = [0, float(np.cos(radians(30))), float(np.sin(radians(30)))]
    assert rub(machine("prismatic", slope)) == pytest.approx(DRY_FRICTION * weight * np.cos(radians(30)))
    assert rub(machine("prismatic", [0, 1, 0], friction=q("0 N"))) == 0
    assert rub(machine("prismatic", [0, 1, 0], friction=q("1 N"))) == 1


def test_heat_of_a_stepper_follows_its_current() -> None:
    motor = get_part("stepperonline-17hs19-2004s1")
    assert motor
    for amps in (2.0, 1.0):
        curve = motor_curve(motor, q("24 V"), q(amps, "A"))
        warm = warming(motor, curve.points[0].torque.m_as("N*m"))
        assert warm
        watts = warm.watts(np.zeros(5))
        assert watts == pytest.approx(amps**2 * 1.6, rel=1e-6)  # also at standstill
        area = 2 * (0.0423**2 + 2 * 0.0423 * 0.048)
        assert warm.temperature(watts) == pytest.approx(25 + watts / (10 * area), rel=1e-6)


def test_heat_of_a_servo_grows_with_the_square_of_its_torque() -> None:
    servo = get_part("towerpro-mg996r")
    assert servo and (warm := warming(servo, 0.92))
    stall = warm.stall_torque
    assert warm.watts(np.full(9, stall)) == pytest.approx(6 * 2.5)
    assert warm.watts(np.full(9, stall / 2)) == pytest.approx(6 * 2.5 / 4)
    assert warm.watts(np.array([0, stall])) == pytest.approx(6 * 2.5 / 2)


def swing(wind: str | None = None, amps: float = 2) -> ScenarioResult:
    motor = get_part("stepperonline-17hs19-2004s1")
    assert motor
    assembly = machine(
        "revolute", [0, 0, 1], limits=JointLimits(lower=q("-90 deg"), upper=q("90 deg"))
    ).model_copy(update={"actuators": [Actuator(
        id="m", joint_id="j", kind="stepper", component_id=motor.id,
        torque_speed_curve=motor_curve(motor, q("24 V"), q(amps, "A")).points,
    )]})  # fmt: skip
    parts = {"base": part("base", 1, None), "sail": part("sail", 0.1, PLATE, middle=0.2)}
    scenario = Scenario(
        moves=[Move(joint_id="j", to=q("30 deg"), duration=q("1 s"))],
        wind=q(wind) if wind else None, wind_direction=[0, -1, 0],
    )  # fmt: skip
    model = build_model(assembly, parts, {motor.id: motor})
    return run_scenario(assembly, model, scenario, parts=parts)


def test_a_run_in_the_wind_needs_more_torque_and_says_so() -> None:
    calm, windy = swing(), swing("8 m/s")
    push = FULL * 0.08 * 64 * 0.2  # N*m on the sail that stands square to it
    more = windy.channels["tau_req(m)"][0] - calm.channels["tau_req(m)"][0]
    assert more == pytest.approx(push, rel=0.01)
    assert any("Still air" in a for a in calm.assumptions)
    assert any("steady wind of 8 m/s" in a for a in windy.assumptions)
    with pytest.raises(ValidationFailed, match="0 to 60"):
        swing("90 m/s")


def test_a_run_names_the_temperature_and_warns_only_when_it_is_hot() -> None:
    run = swing()
    warm = run.parameters["temperature(m)"]
    assert 70 < warm.m_as("degC") < 85  # type: ignore[union-attr]
    assert any("PLA part" in a for a in run.assumptions)
    assert not any("PLA part" in a for a in swing(amps=1).assumptions)
